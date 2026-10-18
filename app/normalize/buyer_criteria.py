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

    accept("admin_fee_pln_month", [
        float(re.sub(r"[\s.]", "", m).replace(",", "."))
        for m in re.findall(
            r"\b(?:czynsz(?:\s+administracyjny)?|oplaty administracyjne)"
            r"(?:\s+z mediami)?"
            r"\s*(?:wynosi|w wysokosci|:|-)?\s*(\d{1,4}(?:[ .,]\d{3})?(?:,\d{2})?)"
            r"\s*(?:zl|pln)(?!\s*(?:/\s*(?:m2|rok)|za\s+rok))", text
        )
        if not re.search(r"\b(?:najem|wynajem|odstepne)\b", text)
    ])
    floor_values = [int(v) for pair in re.findall(
        r"\b(?:pietro\s*:?\s*(\d+)|(?<!\d)(\d+)\.?\s*pietr(?:o|ze))\b", text
    ) for v in pair if v]
    if re.search(r"\b(?:parter|parterze)\b", text):
        floor_values.append(0)
    accept("floor", floor_values)
    pairs = re.findall(r"pietro\s*:?\s*(\d+|parter)\s*/\s*(\d+)", text)
    accept("total_floors", [int(total) for _, total in pairs if int(total) > 0])
    no_elevator = r"bez windy|brak windy|nie ma windy|winda\s*:\s*(?:nie|brak)"
    negative = bool(re.search(rf"\b(?:{no_elevator})\b", text))
    positive_text = re.sub(no_elevator, "", text)
    positive_text = "\n".join(
        clause for clause in re.split(r"[;\n.!?]+", positive_text)
        if not re.search(r"\b(?:planowan\w*|bedzie|zostanie|nie)\b", clause)
    )
    positive = bool(re.search(r"\b(?:winda|winde|z winda|winda\s*:\s*tak)\b", positive_text))
    accept("elevator", ([False] if negative else []) + ([True] if positive else []))
    modes = {
        "tram": r"(?:przystanek tramwajowy|przystanku tramwajowego|tramwaj|tramwaju)",
        "rail": r"(?:stacja kolejowa|stacji kolejowej|stacja skm|skm|ska|kolej|pociag)",
        "bus": r"(?:przystanek autobusowy|przystanku autobusowego|autobus|autobusu)",
    }
    transport_text = "\n".join(
        clause for clause in re.split(r"[;\n.!?]+", text)
        if not re.search(r"\b(?:planowan\w*|bedzie|zostanie)\b", clause)
    )
    for mode, pattern in modes.items():
        for unit, suffix in ((r"m(?:etrow)?\b", "meters"), (r"min(?:ut(?:y)?)?\b", "minutes")):
            values = re.findall(
                rf"\b{pattern}\s*(?:[:\-]|w odleglosci|ok\.)?\s*(\d+)\s*{unit}", transport_text
            ) + re.findall(
                rf"\b(\d+)\s*{unit}\s*(?:(?:pieszo|piechota)\s+)?do\s+{pattern}\b", transport_text
            )
            accept(f"{mode}_{suffix}", [int(v) for v in values])
    ownership = []
    legal_unclear = bool(re.search(
        r"\b(?:nie jest|nie ma|brak|bez|nieuregulowan\w*|niejasn\w*)\b[^.;\n]{0,35}"
        r"(?:wlasnosc|ksieg\w* wieczyst\w*|kw)\b|"
        r"\b(?:kw|ksiega wieczysta)\s+(?:nie|w trakcie|do zalozenia)\b", text
    ))
    if re.search(r"\b(?:pelna|odrebna) wlasnosc\b", text) and not legal_unclear:
        ownership.append("full_ownership")
    if re.search(r"spoldzielcze wlasnosciowe", text):
        ownership.append("cooperative_ownership")
    if re.search(
        r"\b(?:udzial w|udzialy w|spoldzielcze lokatorskie|nieuregulowany stan prawny)", text
    ):
        ownership.append("requires_review")
    if not ownership and re.search(r"\b(?:ksiega wieczysta|kw)\b", text) and not legal_unclear:
        ownership.append("land_register_stated")
    if legal_unclear:
        ownership = ["requires_review"]
    accept("ownership_type", ownership)
    building = []
    # Future, negated and hypothetical works do not establish completed works.
    building_text = "\n".join(clause for clause in re.split(r"[;\n.!?]+", text) if not re.search(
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
    major_work = (
        r"(?:wymaga\w* (?:generalnego |kapitalnego )?remontu|"
        r"do (?:generalnego |kapitalnego )?remontu)"
    )
    if re.search(rf"\b{subject}\s+(?:jest\s+)?{major_work}", building_text):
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
