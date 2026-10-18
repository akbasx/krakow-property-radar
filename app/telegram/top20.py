"""On-demand Top 20: one editable message, stable order, live buyer state."""

import argparse
import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, replace
from datetime import UTC, datetime
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from sqlalchemy import URL
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.monitoring.duplicate_clusters import find_possible_candidates
from app.recommendations.candidate_decision import candidate_decision
from app.recommendations.decisions import BuyerDecisionService
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.recommendations.formatter import format_top20_candidate
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.telegram.controls import build_followup_keyboard

_NAV = re.compile(r"top:([a-f0-9]{16}):(\d{1,2})(:r)?\Z")
DEFAULT_DIRECTORY = Path("data/telegram_top20")


def parse_navigation(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > 64:
        return None
    match = _NAV.fullmatch(value)
    if match is None or int(match[2]) >= 20:
        return None
    return match[1], int(match[2])


def page_context(message):
    """The refresh button carries this message's stable snapshot/page identity."""
    if not isinstance(message, dict):
        return None
    markup = message.get("reply_markup")
    if not isinstance(markup, dict):
        return None
    rows = markup.get("inline_keyboard", [])
    if not isinstance(rows, list):
        return None
    contexts = []
    for row in rows:
        if isinstance(row, list):
            for button in row:
                data = button.get("callback_data") if isinstance(button, dict) else None
                if isinstance(data, str) and data.endswith(":r"):
                    parsed = parse_navigation(data)
                    if parsed:
                        contexts.append(parsed)
    return contexts[0] if len(contexts) == 1 else None


def html_units(text):
    class TextParser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts = []

        def handle_data(self, data):
            self.parts.append(data)

    parser = TextParser()
    parser.feed(text)
    return len("".join(parser.parts).encode("utf-16-le")) // 2


def build_snapshot(database, profile_path, *, now=None):
    """Take an online SQLite backup, then release production before expensive ranking."""
    path = Path(database).resolve(strict=True)
    with TemporaryDirectory(prefix="radar-top20-") as directory:
        copy = Path(directory) / "inventory.db"
        source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        target = sqlite3.connect(copy)
        try:
            source.backup(target, pages=256, sleep=0.05)
        finally:
            target.close()
            source.close()
        return _build_snapshot(copy, profile_path, now=now)


def _build_snapshot(database, profile_path, *, now=None):
    """Reuse the CURRENT calibrated buyer report and its existing duplicate suppression.

    One read-only SQLite transaction; no migrations, translations, event/history writes.
    The older launch-preview's proposed selection policy is deliberately not activated.
    """
    now = now or datetime.now(UTC)
    path = Path(database).resolve(strict=True)
    url = URL.create("sqlite", database=path.as_uri(), query={"mode": "ro", "uri": "true"})
    engine = create_database_engine(url)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA query_only=ON")
            connection.exec_driver_sql("BEGIN")
            repository = ListingRepository(sessionmaker(bind=connection, expire_on_commit=False))
            service = RecommendationService(
                repository, load_search_profile(profile_path),
                RecommendationSettings.from_environment()
            )
            candidates = service.buyer_ranking_candidates(limit=20, now=now)
            # Same review context as the current buyer-ranking CLI. No extra suppression.
            identities = {candidate.database_id for candidate in candidates}
            related = {}
            if identities:
                for pair in find_possible_candidates(
                    repository, listing_id=None, listing_ids=identities, min_score=75
                ):
                    first, second = pair.listing_a.database_id, pair.listing_b.database_id
                    if first in identities:
                        related.setdefault(first, set()).add(second)
                    if second in identities:
                        related.setdefault(second, set()).add(first)
            candidates = [replace(
                candidate, possible_duplicate_ids=tuple(sorted(
                    set(candidate.possible_duplicate_ids)
                    | related.get(candidate.database_id, set())
                ))
            ) for candidate in candidates]
            cards = []
            for index, candidate in enumerate(candidates):
                similar = tuple(
                    other.database_id
                    for other in candidates
                    if (
                        other.database_id != candidate.database_id
                        and other.listing.city == candidate.listing.city
                        and other.listing.district == candidate.listing.district
                        and other.listing.property_type is candidate.listing.property_type
                        and other.listing.price_pln == candidate.listing.price_pln
                        and other.listing.area_m2 == candidate.listing.area_m2
                        and other.listing.rooms == candidate.listing.rooms
                    )
                )
                decision = candidate_decision(candidate, similar_offer_ids=similar)
                cards.append(
                    {
                        "listing_id": candidate.database_id,
                        "html": format_top20_candidate(
                            candidate,
                            rank=index + 1,
                            total=len(candidates),
                            similar_offer_ids=similar,
                        ),
                        "price_pln": candidate.listing.price_pln,
                        "area_m2": candidate.listing.area_m2,
                        "location": ", ".join(
                            p for p in (candidate.listing.district, candidate.listing.city) if p
                        ),
                        "score": candidate.buyer_assessment.ranking_score,
                        "tier": candidate.buyer_assessment.recommendation_class.value,
                        "decision": asdict(decision),
                        "questions": decision.questions,
                    }
                )
            return {"generated_at": now.isoformat(), "cards": cards}
    finally:
        engine.dispose()


def save_snapshot(snapshot, directory=DEFAULT_DIRECTORY):
    """Persist presentation only, atomically, with no buyer choices or credentials."""
    content = json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")
    token = hashlib.sha256(content).hexdigest()[:16]
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        temporary.replace(directory / f"{token}.json")
    finally:
        temporary.unlink(missing_ok=True)
    return token


class Top20Browser:
    def __init__(self, api, followups, decisions, *, labels=None, directory=DEFAULT_DIRECTORY,
                 database="data/property_radar.db", profile="config/search_profile.yaml"):
        self.api = api
        self.followups = followups
        self.decisions = decisions
        self.labels = dict(labels or {})
        self.directory = Path(directory)
        self.database = database
        self.profile = profile

    def generate(self):
        snapshot = build_snapshot(self.database, self.profile)
        return save_snapshot(snapshot, self.directory), snapshot

    def page(self, token, index):
        if parse_navigation(f"top:{token}:{index}") is None:
            raise ValueError("Invalid Top 20 page.")
        snapshot = json.loads((self.directory / f"{token}.json").read_text(encoding="utf-8"))
        cards = snapshot["cards"]
        if not 0 <= index < len(cards) <= 20:
            raise ValueError("Top 20 page not available.")
        card = cards[index]
        state = self.followups.get(card["listing_id"])
        decisions = self.decisions.get(card["listing_id"]) if self.decisions else None
        lines = [
            f"<b>Kraków Property Radar · current Top {len(cards)}</b>",
            f"Inventory snapshot: {escape(snapshot['generated_at'][:16])} UTC. "
            "Use /top20 for fresh rankings.",
            card["html"],
        ]
        if decisions:
            for buyer, decision in decisions.choices:
                if decision is not None:
                    label = self.labels.get(buyer, "Buyer")[:60]
                    text = {"INTERESTED": "⭐ Interested", "REJECTED": "🚫 Rejected",
                            "NEEDS_INFO": "❓ Need info"}[decision.value]
                    lines.append(f"{escape(label)}: {text}")
        if state.status is not FollowupStatus.NEW:
            label = {FollowupStatus.CONTACTED: "☎️ Contacted",
                     FollowupStatus.VIEWING_BOOKED: "📅 Viewing booked",
                     FollowupStatus.VIEWED: "👀 Viewed"}.get(
                         state.status, state.status.value.replace("_", " ").title()
                     )
            if state.status is FollowupStatus.VIEWING_BOOKED and state.viewing_at:
                label += state.viewing_at.astimezone(UTC).strftime(
                    " · %Y-%m-%d %H:%M UTC"
                )
            lines.append(f"Household: {label}")
        text = "\n\n".join(lines)
        if html_units(text) > 4096:
            raise ValueError("Top 20 card exceeds Telegram's text limit.")
        markup = build_followup_keyboard(
            state.listing_id, state.status, decisions=decisions, labels=self.labels,
            legacy=self.decisions is None,
        )
        # State is already in the body. Keep only the three established action rows.
        markup["inline_keyboard"] = [
            row for row in markup["inline_keyboard"]
            if not all(button["callback_data"].endswith(":STATUS") for button in row)
        ]
        navigation = []
        if index > 0:
            navigation.append({"text": "‹ Previous", "callback_data": f"top:{token}:{index - 1}"})
        navigation.append({"text": f"{index + 1}/{len(cards)} · Refresh",
                           "callback_data": f"top:{token}:{index}:r"})
        if index + 1 < len(cards):
            navigation.append({"text": "Next ›", "callback_data": f"top:{token}:{index + 1}"})
        markup["inline_keyboard"].append(navigation)
        return text, markup

    def send(self, chat_id):
        token, snapshot = self.generate()
        if not snapshot["cards"]:
            self.api.send_message_to_chat(chat_id, "No current Top 20 candidates.")
            return None
        text, markup = self.page(token, 0)
        return self.api.send_card(chat_id, text, reply_markup=markup)

    def edit(self, chat_id, message_id, token, index):
        text, markup = self.page(token, index)
        return self.api.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text, reply_markup=markup
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="data/property_radar.db")
    parser.add_argument("--profile", default="config/search_profile.yaml")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--send", action="store_true", help="Intentionally send ONE browsable card")
    args = parser.parse_args(argv)
    snapshot = build_snapshot(args.database, args.profile)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "top20.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
    report = "# Current calibrated Top 20\n\n" + "\n\n---\n\n".join(
        card["html"] for card in snapshot["cards"]
    )
    (args.output / "top20.md").write_text(report, encoding="utf-8")
    token = save_snapshot(snapshot)
    if args.send:
        from app.telegram.client import TelegramClient
        from app.telegram.settings import TelegramSettings
        settings = TelegramSettings.from_environment()
        engine = create_database_engine(f"sqlite:///{Path(args.database).as_posix()}")
        try:
            factory = sessionmaker(engine, expire_on_commit=False)
            decisions = BuyerDecisionService(factory, settings.require_allowed_user_ids())
            decisions.require_ready()
            browser = Top20Browser(TelegramClient(settings), BuyerFollowupService(factory),
                                   decisions, labels=dict(settings.buyer_labels))
            if not snapshot["cards"]:
                raise ValueError("No current Top 20 to deliver.")
            text, markup = browser.page(token, 0)
            result = browser.api.send_card(settings.chat_id, text, reply_markup=markup)
            receipt = {"token": token, "message_id": result["message_id"],
                       "chat_id": result["chat"]["id"], "cards": len(snapshot["cards"])}
            (args.output / "delivery.json").write_text(
                json.dumps(receipt, indent=2), encoding="utf-8"
            )
        finally:
            engine.dispose()
    print(f"Top 20 prepared: {len(snapshot['cards'])} cards; snapshot {token}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
