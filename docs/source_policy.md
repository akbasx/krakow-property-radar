# Source access policy

This document records engineering constraints for future property-listing inputs. It does not make legal conclusions.

## General strategy

Use sources in this order:

1. Official APIs or feeds.
2. User-authorized saved-search email alerts.
3. Public-page parsing only when automated access is permitted.

Browser automation must never be used to bypass CAPTCHA, WAF, login restrictions, anti-bot controls, rate limits, or other access restrictions. A permissive `robots.txt` file does not override contractual restrictions. Every real source requires a short documented access and compliance note before implementation. If compliance is uncertain, implementation of that adapter must stop until reviewed.

## RynekPierwotny

Do not implement automated scraping without explicit permission. Potential future mechanisms are an official API or feed, explicit permission, or a user-controlled alert email when that use is permitted.

## OLX

OLX provides an official Developer API, but its current purpose is managing adverts in the authenticated user's account. It does not provide general retrieval of other users' listings and must not be treated as a public property-search API.

