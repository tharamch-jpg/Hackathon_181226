[README_API_python.md](https://github.com/user-attachments/files/36542795/README_API_python.md)
# Token Cockpit API (mock)

Python 3, no dependencies. Data is held in memory; actions change state until restart or reset.

    DATA_DIR=./mock-data PORT=8080 python3 server.py

Put the 8 JSON files in `mock-data/` as `cards.json`, `customers.json`, `devices.json`,
`notifications.json`, `wallets.json`, `token_events.json`, `tokens.json`, `transactions.json`.
CORS is open, so the UI can call it from any port.

## Mock auth
Send headers `X-Role` and `X-Bank-Id` (or `?role=&bankId=` for browser testing).

| Role | Scope | Actions |
|---|---|---|
| internal-team-lead | all banks | view, history, block, reactivate, delete, panic |
| internal-intern | all banks | view |
| bank-admin | own bank | view, history, block, panic |
| client-advisor | own bank | view, history |

Banks: UBS, PostFinance, TopCard. Out-of-scope records return 404 (never 403) so nothing leaks.

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| GET | /api/attributes | Attribute catalog: label, key, group, available_today, core |
| GET | /api/clients?q= | Find clients by name, id or last 4 of card |
| GET | /api/cards/{cardId}/tokens | **Card view**: card + its tokens |
| GET | /api/clients/{custId}/cards | Client view: all cards with tokens |
| GET | /api/devices/{devId}/tokens | Device view: tokens on the device, with client and card |
| GET | /api/tokens/{tokenId} | One token, all attributes |
| GET | /api/tokens/{tokenId}/history | Events with notifications |
| POST | /api/tokens/{tokenId}/suspend / reactivate / delete | Token actions, body `{"reason": "CUSTOMER_REQUEST"}` |
| POST | /api/cards/{cardId}/panic, /api/clients/{custId}/panic | Suspends **device tokens only** |
| POST | /api/admin/reset | Reload the data |

List endpoints take `?view=core|extended` (default core), `?status=ACTIVE,SUSPENDED`
and `?type=DEVICE|MERCHANT_CARD_ON_FILE`. Deleted and blocked tokens are always included
unless filtered out.

Every response has `meta.not_available_today` (colour these differently) and
`meta.allowed_actions`; each token has `allowed_actions` for its buttons.

Errors: 401 UNAUTHENTICATED, 403 NOT_PERMITTED, 404 NOT_FOUND, 409 INVALID_STATE / CARD_NOT_ACTIVE, 400 BAD_REQUEST.

## Known data limitations (for the final presentation)
- No DELETED event or deletion date in the data; `deletion_date` is only set by a delete action in this session.
- `device_name` is null for 62 devices; the API returns a fallback label and `device_name_missing: true`.
- Devices list several banks; tokens carry one bank. Device view filters tokens to the caller's bank.
- 144 ACTIVE tokens sit in SUSPENDED wallets; 182 SUSPENDED tokens have no suspension event.
- Fields after "SMS destination" in the UI list were cut off in the paste; location, merchant and card-status fields come from the cheat sheet (marked `cheat_sheet_provisional`).
