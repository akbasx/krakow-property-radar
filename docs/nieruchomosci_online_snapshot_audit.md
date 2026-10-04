# Nieruchomosci Online local snapshot audit

Audit date: 2026-10-04 (Europe/Warsaw). No production import authorized or performed.

Access/compliance: manually saved local HTML only; no website requests, redirects, browser automation, or obfuscated-link decoding. Production SQLite was opened with mode=ro and PRAGMA query_only=ON.

Both searches use #main-sub > section.tiles > #tilesWrapper and card-local div.tile.tile-tile[data-id] containers. Ordinary, promoted (data-pie=prime), and investment-strip unit cards share the core fields. Desktop/mobile pagination is outside the cards. Explicit archive cards (data-pie=archive / Archiwalne) retain facts but have obfuscated title spans; they are skipped. All 35 files are readable and have a closing HTML document; no truncated snapshot was found. HTML-only saves retain required active-card facts. Navigation, footer, editorial, agency, account, saved-search, and unrelated recommendations are excluded by the result-region/card boundary.

## Gmail identity and field semantics

The internal source is `nieruchomosci_online`. Authorized alert mail comes from
`support@nieruchomosci-online.pl` with a subject containing the existing new-listing
keywords. The email parser finds the nearest price/area-bearing ancestor for a direct
offer link, uses a nonempty link for its title, and reads the visible locality plus
voivodeship line. Shared helpers parse price, decimal area, explicit room count,
floor/total floors, year, street, condition and optional amenity evidence. There was
no tracking-wrapper decoder in this source's Gmail parser; none was found in active
saved cards. The numeric `/<id>.html` identity convention is unchanged.

Both adapters now share strict direct HTTPS URL validation: the portal host or one
locality subdomain, a property-specific slug, and a numeric listing token. Unsafe
schemes, credentials, ports (including an empty port), deceptive hosts, dot segments,
encoded path separators and unrelated routes are rejected. Concrete new-build unit
URLs and the observed furnished-house URL variant resolve their type explicitly.
There is no title/price/position identity or URL-hash fallback.

The HTML adapter uses dedicated card-local title, price, area, room and location
nodes; plot size never supplies house floor area. Location excludes search-radius
text and distinguishes a visible locality from its neighbourhood. Structured floor,
year and market metadata are retained where present. Shared condition semantics
remain unchanged; recent construction alone does not imply finished interiors.
Parking is confirmed only from explicit listing-specific title or structured evidence,
not nearby amenity copy. Missing optional facts remain unknown. Price per square metre
uses the existing shared model's computation; no plot-size schema was added.

## Per-file audit

| File | Raw cards | Valid cards | Unique | Skipped | Promoted |
|---|---:|---:|---:|---:|---:|
| apartments_p1.html | 41 | 40 | 40 | 1 | 41 |
| apartments_p10.html | 42 | 41 | 41 | 1 | 0 |
| apartments_p11.html | 43 | 43 | 43 | 0 | 0 |
| apartments_p12.html | 41 | 41 | 41 | 0 | 0 |
| apartments_p13.html | 41 | 41 | 41 | 0 | 0 |
| apartments_p14.html | 41 | 41 | 41 | 0 | 0 |
| apartments_p15.html | 41 | 38 | 38 | 3 | 0 |
| apartments_p16.html | 41 | 40 | 40 | 1 | 0 |
| apartments_p17.html | 41 | 41 | 41 | 0 | 0 |
| apartments_p18.html | 41 | 41 | 41 | 0 | 0 |
| apartments_p19.html | 41 | 7 | 7 | 34 | 0 |
| apartments_p2.html | 44 | 43 | 43 | 1 | 44 |
| apartments_p20.html | 41 | 0 | 0 | 41 | 0 |
| apartments_p21.html | 25 | 0 | 0 | 25 | 0 |
| apartments_p3.html | 47 | 47 | 47 | 0 | 2 |
| apartments_p4.html | 46 | 45 | 45 | 1 | 0 |
| apartments_p5.html | 46 | 46 | 46 | 0 | 0 |
| apartments_p6.html | 44 | 43 | 43 | 1 | 0 |
| apartments_p7.html | 43 | 43 | 43 | 0 | 0 |
| apartments_p8.html | 43 | 43 | 43 | 0 | 0 |
| apartments_p9.html | 44 | 42 | 42 | 2 | 0 |
| houses_p1.html | 41 | 36 | 36 | 5 | 41 |
| houses_p10.html | 41 | 40 | 40 | 1 | 0 |
| houses_p11.html | 41 | 36 | 36 | 5 | 0 |
| houses_p12.html | 41 | 0 | 0 | 41 | 0 |
| houses_p13.html | 41 | 0 | 0 | 41 | 0 |
| houses_p14.html | 17 | 0 | 0 | 17 | 0 |
| houses_p2.html | 41 | 38 | 38 | 3 | 12 |
| houses_p3.html | 41 | 39 | 39 | 2 | 0 |
| houses_p4.html | 41 | 38 | 38 | 3 | 0 |
| houses_p5.html | 41 | 36 | 36 | 5 | 0 |
| houses_p6.html | 41 | 38 | 38 | 3 | 0 |
| houses_p7.html | 41 | 37 | 37 | 4 | 0 |
| houses_p8.html | 41 | 36 | 36 | 5 | 0 |
| houses_p9.html | 41 | 37 | 37 | 4 | 0 |

## Apartments

- Files: 21; raw/valid/unique/skipped: 877/766/766/111.
- Promoted cards: 87; explicit IDs: 766; fallback IDs: 0.
- Within/across-file duplicates: 0/0.
- Price range: [312283, 900000] PLN; area range: [60.0, 158.0] m2.
- Missing price: 0.
- Missing area: 1.
- Missing rooms: 1.
- Missing location: 0.
- Missing canonical_url: 0.
- Skip reasons: archived_listing=100, conflicting_rooms=10, missing_area=1, missing_rooms=1.

Retained examples:

- [26934048](https://krakow.nieruchomosci-online.pl/mieszkanie,m3,z-oddzielna-kuchnia/26934048.html): Mieszkanie 3-pokojowe, ul. Jerzmanowskiego; Kraków; 879000 PLN; 67.4 m2; 3 rooms.
- [24425897](https://krakow.nieruchomosci-online.pl/nowe-mieszkanie,start-city-2/24425897.html): Mieszkanie 3-pokojowe, ul. Republiki Korczakowskiej 21; Kraków; 850124 PLN; 61.16 m2; 3 rooms.
- [26916266](https://wieliczka.nieruchomosci-online.pl/mieszkanie,m4,z-aneksem-kuchennym/26916266.html): Mieszkanie z ogródkiem, ul. Podgórska; Wieliczka; 899000 PLN; 96.29 m2; 4 rooms.

Skipped examples:

- card 38 (26836522): conflicting_rooms
- card 24 (26976538): conflicting_rooms
- card 38 (26140215): missing_area, missing_rooms
- card 39 (26953816): conflicting_rooms
- card 41 (26957258): conflicting_rooms
- Archive cards are explicitly skipped, including pages consisting entirely of archival offers.

## Houses

- Files: 14; raw/valid/unique/skipped: 550/411/411/139.
- Promoted cards: 53; explicit IDs: 411; fallback IDs: 0.
- Within/across-file duplicates: 0/0.
- Price range: [237000, 900000] PLN; area range: [60.0, 600.0] m2.
- Missing price: 0.
- Missing area: 0.
- Missing rooms: 3.
- Missing location: 0.
- Missing canonical_url: 0.
- Skip reasons: archived_listing=100, conflicting_rooms=2, conflicting_usable_area=34, missing_rooms=3.

Retained examples:

- [26812795](https://wegrzce-wielkie.nieruchomosci-online.pl/dom,na-sprzedaz/26812795.html): Dom szeregowy Węgrzce Wielkie; Węgrzce Wielkie; 849000 PLN; 82.75 m2; 4 rooms.
- [26108346](https://czechowka.nieruchomosci-online.pl/dom,na-sprzedaz/26108346.html): Dom bliźniak Czechówka; Czechówka; 749000 PLN; 92.0 m2; 4 rooms.
- [25175763](https://grabie.nieruchomosci-online.pl/dom-wolnostojacy,surowy-zamkniety/25175763.html): Dom z tarasem Grabie; Grabie; 749000 PLN; 129.0 m2; 3 rooms.

Skipped examples:

- card 4 (26899804): conflicting_usable_area
- card 8 (26883095): conflicting_usable_area
- card 15 (26914522): conflicting_usable_area
- card 30 (26996041): conflicting_rooms
- card 35 (26452534): conflicting_usable_area
- Archive cards are explicitly skipped, including pages consisting entirely of archival offers.

## Production identity audit

- Production total: 2731; Nieruchomosci Online rows: 105.
- Parsed existing matches: 90; genuinely new identities: 1087.
- Identity/type audit findings: 0; same-source duplicate identities: 0; incompatible existing URL/ID conventions: 0.
- Identity is the numeric token in a validated direct HTTPS property URL. Gmail and HTML share the same URL/type helpers; no URL hash fallback is used. No tracking wrappers were evidenced in active cards; opaque wrappers are rejected, not resolved.
- Sparse seeds preserve existing title, URL, location, price, parking, finish, year, floor, street and outdoor facts; only observation timestamps may advance.
- Future seed imports use the existing InventoryService: no monitoring events, price-history transitions, notification outbox intents, Telegram sends, or Daily Top Picks execution.
- Counts describe retained parser candidates, not a promise that every candidate passes the configured import hard filters.
