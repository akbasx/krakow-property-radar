# Saved-card evidence parity

Access/compliance: Otodom, OLX, Morizon, Gratka, Nieruchomości Online and
Domiporta changes use existing user-saved local HTML and stored offer text only.
No website requests, link following, access-control changes or new source access.

The independent adapters retain their existing identity, price, area and DOM
boundaries. OLX exposes its title as optional evidence. Otodom additionally reads
the observed `searchAds.items[].shortDescription` in the saved page JSON, bound
to the exact visible card URL and title; advertising tags are ignored. Existing
fallback identities continue to use the original location alone. Other adapters
expose their existing offer-local snippets and
structured construction labels. The existing enrichment-readiness rules and
conflict resolver normalize parking, construction year and condition equally.
Parking quotations retain explicit purchase prices for the existing cost parser.
The existing Otodom and shared portal email-card entrypoints use those same
rules on their already bounded authorized alert text. Other fields and email
identity/event handling retain their existing paths.

Offer attachment is required for parking; surrounding public/street/agency
facilities stay unknown. Narrative building years and completed handovers are
accepted only through explicit construction wording, within the observation year.
Planned/future handovers and renovation dates remain text evidence.

Whole-unit renovation must name the unit. Move-in-ready copy, partial room or
building work, and shell construction do not establish renovated interiors.
Opposing facts remain unresolved. Historical verified facts/manual overrides are
not rewritten by classification. Scoring weights and ranking gates are unchanged.
Light refreshing (`do odświeżenia`) stays unknown; the existing enum does not
separate it from renovation. Shell/developer alternatives and descriptions with
an explicitly different apartment area cannot supply a confident finish fact.

Production backfill is a separate reviewed operation using the existing SQLite
backup, maintenance barrier and correction transaction facilities. It must protect
all cluster-member manual facts and preserve every unrelated field/table.
