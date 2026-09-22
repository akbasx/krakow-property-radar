from types import SimpleNamespace

from app.monitoring.enrichment_queue import critical_missing, select_display_url


def listing(**changes):
    values = {
        "has_parking": None,
        "street": None,
        "construction_year": None,
        "condition": None,
        "floor": None,
        "has_garden": None,
        "has_balcony": None,
        "has_terrace": None,
        "url": "",
        "title": "",
        "description": "",
        "property_type": SimpleNamespace(value="apartment"),
    }
    values.update(changes)
    return SimpleNamespace(**values)


def test_critical_missing_keeps_unknown_parking_distinct_from_false() -> None:
    assert "parking" in critical_missing(listing())
    assert "parking" not in critical_missing(listing(has_parking=False))


def test_critical_missing_uses_only_explicit_persisted_facts() -> None:
    missing = critical_missing(listing())

    assert {"exact address", "construction year", "condition / renovation requirement"} <= set(
        missing
    )
    assert {"floor", "elevator", "balcony / terrace", "source URL"} <= set(
        missing
    )


def test_known_fields_leave_only_unknown_elevator() -> None:
    missing = critical_missing(
        listing(
            has_parking=True,
            street="Example 1",
            construction_year=2020,
            condition="good",
            floor=2,
            has_garden=False,
            has_balcony=True,
            url="https://example.test/listing",
        )
    )

    assert missing == ("elevator",)


def test_house_omits_generic_apartment_checks_but_keeps_garden_when_explicit() -> None:
    missing = critical_missing(
        listing(property_type=SimpleNamespace(value="house"), title="Dom z ogrodem")
    )

    assert "garden legal status" in missing
    assert not {"floor", "elevator", "balcony / terrace"} & set(missing)


def test_apartment_without_garden_evidence_does_not_request_garden_status() -> None:
    assert "garden legal status" not in critical_missing(listing())


def manual(**changes):
    values = {"garden": None, "garden_legal_status": None, "elevator": None}
    values.update(changes)
    return SimpleNamespace(**values)


def test_manual_garden_legal_status_is_effective_for_checklist() -> None:
    for status in ("exclusive_use", "shared", "unclear"):
        assert "garden legal status" not in critical_missing(
            listing(has_garden=None, title=""), manual(garden=True, garden_legal_status=status)
        )
    assert "garden legal status" in critical_missing(
        listing(has_garden=None), manual(garden=True, garden_legal_status="unknown")
    )
    assert "garden legal status" not in critical_missing(
        listing(has_garden=True), manual(garden=False, garden_legal_status=None)
    )


def test_manual_elevator_values_resolve_apartment_checklist() -> None:
    for elevator in (True, False):
        assert "elevator" not in critical_missing(listing(), manual(elevator=elevator))


def test_unknown_manual_elevator_remains_requested_for_apartment() -> None:
    assert "elevator" in critical_missing(listing(), manual(elevator=None))


def test_checklist_rendering_does_not_mutate_listing_or_manual_facts() -> None:
    source = listing(has_garden=True)
    verified = manual(elevator=True, garden=True, garden_legal_status="unknown")
    source_before = vars(source).copy()
    verified_before = vars(verified).copy()

    critical_missing(source, verified)

    assert vars(source) == source_before
    assert vars(verified) == verified_before


def test_display_url_prefers_direct_otodom_over_click_tracker() -> None:
    assert select_display_url(
        [
            ("otodom", "https://clicks.alerts.otodom.pl/f/a/token"),
            ("otodom", "https://www.otodom.pl/pl/oferta/home-IDabc"),
        ]
    ) == "https://www.otodom.pl/pl/oferta/home-IDabc"


def test_display_url_hides_tracking_or_truncated_local_fallbacks() -> None:
    assert select_display_url([("otodom", "https://clicks.alerts.otodom.pl/f/a/token")]) is None
    assert select_display_url(
        [("nieruchomosci_online", "https://mnikow.nieruchomosci-online.pl/do")]
    ) is None


def test_display_url_keeps_complete_direct_urls() -> None:
    url = "https://mnikow.nieruchomosci-online.pl/dom/26976101.html"
    assert select_display_url([("nieruchomosci_online", url)]) == url
