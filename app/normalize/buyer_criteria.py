"""Conservative secondary purchase facts from already-authorized listing text.

No network access: all sources use the same parser. Conflicting observations stay
unknown with a caution; explicit structured and manual facts take precedence.
"""

import re
import unicodedata

CRITERIA_COLUMNS = {
    "admin_fee_pln_month": "FLOAT",
    "elevator": "BOOLEAN",
    "tram_meters": "INTEGER",
    "tram_minutes": "INTEGER",
    "rail_meters": "INTEGER",
    "rail_minutes": "INTEGER",
    "bus_meters": "INTEGER",
    "bus_minutes": "INTEGER",
    "ownership_type": "VARCHAR(40)",
    "building_condition": "VARCHAR(30)",
}


def _plain(text):
    return unicodedata.normalize("NFKD", text.lower().replace("ł", "l")).encode(
        "ascii", "ignore"
    ).decode()


def _clauses(text):
    """Retain decimal prices/distances and separate labelled evidence blocks."""
    return re.split(r"[;\n!?]+|(?<!\d)\.(?!\d)", text)


def _amount(value):
    compact = value.replace(" ", "")
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", compact):
        compact = compact.replace(".", "")
    return float(compact.replace(",", "."))


def extract_buyer_criteria(text):
    """Return normalized facts and review cautions, never marketing inferences."""
    text = _plain(text or "")
    facts, cautions = {}, []

    def accept(field, values):
        unique = set(values)
        if len(unique) == 1:
            facts[field] = unique.pop()
        elif unique:
            cautions.append(f"Conflicting {field} evidence; review required")

    money = r"(?:\d{1,3}(?:[ .]\d{3})+(?:[,.]\d{1,2})?|\d{1,5}(?:[,.]\d{1,2})?)"
    fees = []
    for match in re.finditer(
        r"\b(?P<label>czynsz(?:\s+(?:administracyjny|do administracji|do wspolnoty|"
        r"do spoldzielni))?|oplaty administracyjne|monthly administrative charge)"
        rf"(?:\s+z mediami)?\s*(?:wynosi|w wysokosci|:|-)?\s*(?P<amount>{money})"
        r"\s*(?:zl|pln)(?!\s*(?:/\s*(?:m2|rok)|za\s+rok))", text
    ):
        # An investment advertised "pod wynajem" can still state an explicit
        # administrative fee. Bare czynsz near rental wording stays ambiguous.
        if match['label'] == "czynsz" and re.search(
            r"\b(?:najem|wynajem|wynajm\w*|odstepne)\b", text
        ):
            continue
        if re.match(r"\s*(?:za|dotyczy)\s+(?:garaz|parking|miejsce)", text[match.end():]):
            continue
        fees.append(_amount(match['amount']))
    accept("admin_fee_pln_month", fees)
    floor_values = [int(v) for pair in re.findall(
        r"\b(?:pietro\s*:?\s*(\d+)|(?<!\d)(\d+)\.?\s*pietr(?:o|ze))\b", text
    ) for v in pair if v]
    if re.search(r"\b(?:parter|parterze)\b", text):
        floor_values.append(0)
    accept("floor", floor_values)
    pairs = re.findall(r"pietro\s*:?\s*(\d+|parter)\s*/\s*(\d+)", text)
    accept("total_floors", [int(total) for _, total in pairs if int(total) > 0])
    no_elevator = (
        r"bez windy|brak windy|nie ma windy|winda\s*:\s*(?:nie|brak)|"
        r"(?:elevator|lift)\s*:\s*(?:no|false)"
    )
    elevator_text = re.sub(
        r"\b(?:service|goods|car)\s+(?:lift|elevator)\b|"
        r"\b(?:winda|lift)\s+(?:towarow\w*|samochodow\w*|serwisow\w*)\b", "", text
    )
    negative = bool(re.search(rf"\b(?:{no_elevator})\b", elevator_text))
    positive_text = re.sub(no_elevator, "", elevator_text)
    positive_text = "\n".join(
        clause for clause in _clauses(positive_text)
        if not re.search(r"\b(?:planowan\w*|bedzie|beda|zostanie|nie|powstanie|obejmie)\b", clause)
    )
    positive_text = re.sub(
        r"\b(?:winda|elevator|lift)\s+(?:towarow\w*|samochodow\w*|serwisow\w*|"
        r"service|goods|car)\b|\b(?:service|goods|car)\s+(?:lift|elevator)\b",
        "", positive_text,
    )
    positive = bool(re.search(
        r"\b(?:winda|winde|z (?:dwiema|dwoma|dwiema osobowymi|\d+) windami|"
        r"(?:elevator|lift)\s*:\s*(?:yes|true|available))\b", positive_text
    ))
    accept("elevator", ([False] if negative else []) + ([True] if positive else []))
    modes = {
        "tram": r"(?:przystanek (?:autobusowy i )?tramwajowy|przystanku tramwajowego|"
                r"petl[aiy] tramwajow(?:a|ej)|tram stop|tram|tramwaj|tramwaju)",
        "rail": r"(?:stacj[ai] (?:kolejowa|kolejowej|pkp|skm|ska)|"
                r"train station|rail station|train|skm|ska|pkp|kolej|pociag)",
        "bus": r"(?:przystanek autobusowy(?: i tramwajowy)?|przystanku autobusowego|"
               r"bus stop|autobus|autobusu)",
    }
    transport_text = "\n".join(
        clause for clause in _clauses(text)
        if not re.search(r"\b(?:planowan\w*|bedzie|zostanie)\b", clause)
    )
    for mode, pattern in modes.items():
        for unit, suffix in ((r"m(?:etrow)?\b", "meters"), (r"min(?:ut(?:y)?)?\b", "minutes")):
            forward = re.finditer(
                rf"\b{pattern}\s*(?:[:\-]|w odleglosci|znajduje sie|ok\.)?"
                rf"\s*(\d+)\s*{unit}", transport_text
            )
            values = [match[1] for match in forward if not (
                suffix == "minutes" and re.match(
                    r"\s*(?:jazdy|samochodem|do centrum|to (?:the )?(?:city )?cent(?:er|re))",
                    transport_text[match.end():],
                )
            )] + re.findall(
                rf"(?<![\d.,-])\b(\d+)\s*{unit}\s*(?:(?:pieszo|piechota|spacerem|walk)\s+)?"
                rf"(?:do|od|to)\s+{pattern}\b", transport_text
            )
            accept(f"{mode}_{suffix}", [int(v) for v in values])
    ownership = []
    legal_unclear = bool(re.search(
        r"\b(?:nie jest|nie ma|brak|bez|nieuregulowan\w*|niejasn\w*)\b[^.;\n]{0,35}"
        r"(?:wlasnosc|ksieg\w* wieczyst\w*|kw)\b|"
        r"\b(?:kw|ksiega wieczysta)\s+(?:nie|w trakcie|do zalozenia)\b", text
    ))
    legal_future = bool(re.search(
        r"\b(?:ustanowienie|ustanowienia|przetarg|mozna zalozyc|mozliwosc zalozenia)\b|"
        r"\b(?:czy|pytania o|informacje o|zalozeniu)\b[^.;\n]{0,30}\b(?:kw|ksieg)|"
        r"\bkw\s*\?", text
    ))
    if re.search(
        r"\b(?:(?:pelna|odrebna) wlasnosc|wlasnosc wyodrebniona|"
        r"forma wlasnosci\s*:\s*wlasnosc)\b", text
    ) and not legal_unclear and not legal_future:
        ownership.append("full_ownership")
    if re.search(r"spoldzielcze[ -]+wlasnosciowe", text):
        ownership.append("cooperative_ownership")
    if re.search(
        r"\b(?:udzial w|udzialy w|spoldzielcze lokatorskie|nieuregulowany stan prawny)", text
    ):
        ownership.append("requires_review")
    if not ownership and re.search(
        r"\b(?:(?:ksieg[aei]|ksiedze) wieczyst[aej]*|kw)\b", text
    ) and not legal_unclear and not legal_future:
        ownership.append("land_register_stated")
    if legal_unclear:
        ownership = ["requires_review"]
    accept("ownership_type", ownership)
    building = []
    # Future, negated and hypothetical works do not establish completed works.
    building_text = "\n".join(clause for clause in _clauses(text) if not re.search(
        r"\b(?:nie|bez|planowan\w*|bedzie|beda|zostanie|zostana|gdyby)\b", clause
    ))
    subject = r"(?:budynek|blok|kamienica|dach|elewacja|czesci wspolne|instalacje budynku)"
    renovated = (
        r"(?:po (?:(?:generalnym |kapitalnym )?remoncie|termomodernizacji)|"
        r"odnowion\w*|wyremontowan\w*|ocieplon\w*)"
    )
    if re.search(rf"\b{subject}\s+(?:jest\s+)?{renovated}", building_text) or re.search(
        r"\b(?:remont (?:dachu|elewacji|czesci wspolnych)|termomodernizacja budynku|"
        r"wymiana instalacji budynku)\s+(?:zakonczon\w*|wykonan\w*)\b|"
        r"\b(?:wyremontowan\w* (?:dach|elewacja|czesci wspolne)|"
        r"wymienion\w* instalacje (?:w budynku|budynku))\b", building_text
    ):
        building.append("renovated")
    if re.search(rf"\b{subject}\s+(?:jest\s+)?w (?:dobrym|bardzo dobrym) stanie", building_text):
        building.append("good")
    if re.search(
        r"\bbudynek\s*:\s*(?:(?!mieszkan|lokal|kuchni|lazienk)[^;\n]){0,120}"
        r"\bw (?:bardzo )?dobrym stanie\b", building_text
    ):
        building.append("good")
    if re.search(
        r"\b(?:dom po termomodernizacji|wymienion\w* dach|"
        r"odnowion\w* czesci wspolne|klatka schodowa po remoncie|"
        r"w budynku wymieniono instalacje|building (?:has been )?renovated)\b", building_text
    ):
        building.append("renovated")
    major_work = (
        r"(?:wymaga\w* (?:generalnego |kapitalnego )?remontu|"
        r"do (?:generalnego |kapitalnego )?remontu)"
    )
    if re.search(rf"\b{subject}\s+(?:jest\s+)?{major_work}", building_text):
        building.append("needs_major_work")
    if re.search(r"\bbuilding requires major (?:renovation|repair)\b", building_text):
        building.append("needs_major_work")
    if "needs_major_work" in building and len(set(building)) > 1:
        facts["building_condition"] = "mixed"
        cautions.append("Conflicting building condition evidence; review required")
    else:
        accept("building_condition", ["renovated"] if "renovated" in building else building)
    return facts, tuple(cautions)


def secondary_effect(listing):
    """Small independent signals; capped aggregate prevents completeness dominance."""
    points, positives = 0, []
    cautions = list(listing.buyer_criteria_cautions)
    fee = listing.admin_fee_pln_month
    if fee is not None:
        per_m2 = fee / listing.area_m2
        effect = 3 if fee <= 1000 and per_m2 <= 15 else -5 if fee > 1500 or per_m2 > 25 else 0
        points += effect
        if effect > 0:
            positives.append("Reasonable stated administrative fee")
        elif effect < 0:
            cautions.append("High stated administrative fee")
    if listing.floor is not None and listing.property_type.value == "apartment":
        if listing.floor >= 3 and listing.elevator is False:
            points -= 7 if listing.floor >= 5 else 5
            cautions.append("High floor without elevator")
        elif listing.floor >= 2 and listing.elevator is True:
            points += 3
            positives.append("Higher floor with elevator")
        elif listing.floor == 0 and listing.has_garden is not True:
            cautions.append("Ground floor; check privacy/security")
    for mode in ("tram", "rail", "bus"):
        meters, minutes = getattr(listing, f"{mode}_meters"), getattr(listing, f"{mode}_minutes")
        if (meters is not None and meters <= 800) or (minutes is not None and minutes <= 10):
            points += 2 if mode == "bus" else 4
            positives.append(f"Explicit nearby {mode} access")
            break
    if listing.ownership_type in {"full_ownership", "land_register_stated"}:
        points += 2
        positives.append("Ownership/legal register explicitly stated")
    elif listing.ownership_type == "requires_review":
        cautions.append("Stated legal form requires review")
    building = listing.building_condition
    if building in {"renovated", "good"}:
        points += 4 if building == "renovated" else 2
        positives.append(f"Building {building}")
    elif building == "needs_major_work":
        points -= 8
        cautions.append("Building requires major work")
    elif building == "mixed":
        cautions.append("Mixed building evidence; review required")
    return max(-12, min(8, points)), tuple(positives), tuple(cautions)
