# Local Order Document Verification

A web app for the Order Management team. It checks a **Purchase Order (Excel)** against a
**supplier invoice (PDF or photo, printed or handwritten)** using Claude, checks each delivery (invoice ⇄ deli note ⇄
PO balance), and generates the **Packing List (to WH)** Excel file from the deli notes, in the same layout as
`Sample Packing List Form to WH.xlsx`.

## Flow

1. **Invoice Check**: upload the PO Excel file and one or more supplier invoice files (PDF/JPG/PNG, up to 10).
   Claude reads both documents into structured data and matches each invoice line to its PO line, even when the
   supplier wording differs from the SAP description. Python then runs the checks below (all arithmetic is
   deterministic, not AI).
2. **Delivery Check**: the PO, the supplier invoice and the deli notes (PDF, photo or Excel/CSV) of a delivery - see
   *Delivery Check* below.
3. **Packing list (to WH)**, under the Delivery Check result: made from that delivery's **deli notes** (what arrived).
   SAP code and SAP description from the PO, **one row per MFG/EXP batch** with that batch's quantity (whole cartons +
   loose pcs), the deli note date as Deli date, storage temperature from the master data, and a remark from the
   delivery count ("1st Time Delivery", "2nd Time Delivery", ... "Final Delivery" when the PO is complete, "Full
   Delivery" when one delivery did it). The same deli note number twice (e.g. its PDF and its Excel) counts once.
   The **Remarks** column is filled from the Remark printed on the invoice or deli note line (e.g. "1.5%, FOC
   -INV-000307"), on the item's first row; when the item has several lines on that document, the part it is for is
   added: "1.5%, FOC -INV-000307 (12 CTN)".
   The user edits it, then downloads the Excel file; it is saved with the delivery check in History. If any check
   **fails**, the user must tick a confirmation box before generating.
4. **Send email** (next to Generate): enter **To** and **CC** (several addresses with commas), check the subject and
   message, and click **Send**. The server makes the Excel from the table on screen and attaches it, so nobody has to
   generate it first. Replies go to the signed-in user's email; the last To/CC are remembered in that browser.
   Needs the mail settings `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS` in `.env`
   (same names as PAF); without them the form says email isn't set up.

## Checks (MVP scope, mapped to the Local Order Automate modules)

| Module | Check | Result |
|---|---|---|
| 2 Product description matching | Invoice description vs **Supplier Product Description** and PO description vs **SAP Description** in the master data; AI matching when an item is not in the master data | master data says it is another SAP item = **fail**, not in master data = warn, not on PO = **fail** |
| 3 Document data extraction | Claude reads printed and handwritten invoices (English/Myanmar) | unclear lines flagged **warn** |
| 4 Price verification | First the invoice price must be the **same number** as one of the PO prices (per PCS or per CTN). Example: PO 680/PCS and 1000/CTN, invoice 680 → uses 680, basis PCS. If no number is equal and the pieces per carton is known, the price is compared through it: invoice 1,200/PCS × PcsPerCtn 30 = 36,000 = PO price per CTN → pass, basis PCS (half a kyat per piece allowed for a rounded piece price) | no equal / converted PO price = **fail** (`PRICE_TOLERANCE_PCT`, default 0) |
| 5 Qty reconciliation | Invoice qty vs PO qty **in the price-basis unit**; the other unit is converted with pieces per carton (PO 6.3 CTN × 30 = 189 PCS). "2 ctn + 20 pcs" on one line is read as one total | over-delivery = **fail**, partial = warn with balance |
| 6 Packing list validation & generation | In the Delivery Check, from the deli notes: MFG/EXP dates per batch, generates Excel. **Qty (Ctn) = whole cartons, Qty (Pcs) = only the loose pieces of a part carton** (6.3 CTN at 30/ctn → 6 and 9; exactly 6 CTN → 6 and blank) | |

**Pieces per carton** comes from the master data `PcsPerCtn` column; when that is blank, from the packing size on the PO /
invoice (e.g. `1x60`). When both exist and differ, the master data is used and the line shows a note. The line table
shows the PO and the invoice side by side in both units (CTN, PCS, price per CTN, price per PCS, amount); values worked
out with PcsPerCtn are dotted and the compared unit is highlighted. Delivery Check uses the same pieces per carton.
| Header | PO number on invoice, supplier name, currency, invoice total = sum of lines, line qty × price = amount | |

### Master data (upload once, shared)
The **Master Data** tab takes the team's master Excel (e.g. `Master Data for Local Supplier.xlsx`). The header row is
found automatically; it needs **SAP Description** and **Supplier Product Description**, and also uses SAP Code,
Supplier Product Code, Principal, Brand, Cold Chain (Storage Temperature), UOM in PO / in Deli Note/Invoice and Remarks.
It is stored in `data/history.db`, so **everyone who uses this server** gets the same copy and nobody uploads it again.
Uploading a new file replaces the old one. It is used to:
- tell the AI which supplier name belongs to which SAP item; a (practically) identical supplier name or supplier code
  decides the match even over the AI,
- check every matched line: invoice name = master Supplier Product Description of that SAP item (pass) or of another
  SAP item (**fail**),
- fill the packing list's SAP code and storage temperature, and use the master's invoice unit when an invoice does
  not print the unit and the price does not match.

### Several invoices in one check
Drop several invoice files at once. Files with the same invoice number, or a later page without an invoice number,
are joined into one invoice; the very same file or an identical copy is counted once. Each invoice gets its own
document checks; quantities of the same PO item on several invoices (or batches) are **added up** before comparing
with the PO qty. Price history is saved per invoice number.

### Price vs last check (module 4)
Every checked item price is saved. On the next check of the same item (matched by SAP code), the app shows
**last checked price → current price → change %**. A change of `UNUSUAL_PRICE_PCT` (default **10%**) or more is
shown with a **red remark** and counted as "Unusual prices". Prices are compared in the same unit only
(PCS with PCS, CTN with CTN). A re-check of the same invoice number is not compared with itself.

### Delivery Check (modules 5 and 7)
Upload the PO (or pick a PO already saved in History), the **supplier invoice** and the **deli note** of a delivery.
Deli notes can be PDF, photos or **Excel/CSV** files.
An item ordered on **several PO lines** (e.g. 800 CTN + 12 CTN replacement stock / FOC) is **one item**: the lines are
added together (812 CTN) and every step below uses the total, so one delivery of 509 + 303 CTN completes it. A deli
note line with cartons and loose pieces (94 CTN + 9 PCS) counts as 94.3 CTN at 30 pcs/ctn.
1. **Invoice ⇄ deli note**: for every item the product and the quantity are compared (converted with pieces per
   carton when one is in PCS and the other in CTN). A quantity printed **without a unit** is read as PCS or CTN from
   evidence: its price is the PO price per PCS/CTN, it equals the other document, the master data's
   "UOM in Deli Note/Invoice", or the other reading would be far more than ordered; the document's other lines
   without a unit then follow the same unit. Results: Agree / Qty differs / Not on invoice / Not on deli note.
2. **Deduct from the PO**: the **deli note quantity** (what arrived) is deducted, also when the invoice differs -
   suppliers deliver part of an order at a time. A difference is shown in amber with what to follow up
   (e.g. "50 CTN invoiced but not delivered yet", or "ask the supplier for a corrected invoice"). Only a deli note
   quantity that can't be read is not deducted. Re-checking the same deli note number replaces the earlier record.
3. **Next delivery**: "+ Add next delivery" opens the same PO from History; its progress so far is shown, and each
   new delivery is deducted from the remaining balance until the PO reaches 100%.

For every PO item the app shows: ordered qty, each delivery (per deli note), total delivered, **remaining balance**,
a **progress %** bar and status (Complete / In progress / Not delivered / Over-delivered), plus an overall progress ring.

### History
Every invoice check and delivery check is saved to `data/history.db` (SQLite). The History tab lists them with
search and filters; opening one shows the full saved result in review mode, including the saved packing list,
which can be downloaded again. Deleting a record also removes its saved prices and deliveries.

Planned for later: module 1 (pull PO from SAP automatically).

## Run

**Get the code** (needs [Python 3.10+](https://www.python.org/downloads/) and Git):

```powershell
git clone https://github.com/Phyominthet27/LocalOrderingSystem.git
```

The API key (`.env`) and the check history / master data (`data/`) are **not** in Git - each PC keeps its own.

Double-click **`Start Local Order System.bat`** (or the **Local Order System** shortcut on the Desktop).
It opens http://localhost:8000 in your browser. Keep the black window open while you use the app; close it to stop.

- First run creates `.venv` and installs dependencies (needs internet once).
- If no API key is configured, the page shows a **Setup** box: paste your Anthropic key and click **Save key**
  (stored in `.env` on this PC).
- The app listens on `127.0.0.1` only, so it can't be reached from other PCs.

**Demo without an API key:** set `MOCK_AI=1` in `.env`. The app then returns fixed sample data
(Honesty / HS261002 / Moshi chips) for any uploaded files.

## Sign-in: the company Access Portal (like PAF)

On the server everyone signs in with their **Access Portal (UAM) account**, the same account as PAF and the other
company apps. Someone already signed in to the portal goes straight in. Who may use the app is managed in the portal:
**Applications & Roles → Local Order Verification → give users a role**. Without a role the portal doesn't let them in.
This follows the UAM integration guide's **pattern B (server-side sign-in)** with a **confidential** client.

### Roles and permissions

The app checks a **permission** on the server before each action (no permission → `403`); the names below are a
contract: the UAM admin creates exactly these. Today there is **one role, `user`, with all five**; the admin can split
it later (e.g. a read-only viewer) without a code change.

| Permission | Allows |
|---|---|
| `checks.run` | invoice checks, delivery checks, packing lists |
| `history.view` | the History tab, saved checks, PO delivery progress |
| `history.delete` | deleting a saved check |
| `masterdata.view` | seeing the master data |
| `masterdata.upload` | uploading / replacing the master data for everyone |

| Role | Permissions |
|---|---|
| `user` | `checks.run`, `history.view`, `history.delete`, `masterdata.view`, `masterdata.upload` |

People are identified by the token's `sub` (never by email: some staff have none). On your own PC (no `PORTAL_URL`)
everything is allowed.

| `PORTAL_URL` in `.env` | What happens |
|---|---|
| empty (your own PC) | No sign-in, as before. The app answers **only on this PC**; another computer gets "Not available". |
| set (the server) | Every page asks for the Access Portal sign-in. The header shows the user's name and a **Sign out** button (it signs out of the portal too, like PAF). |

- The app's server does the standard OpenID Connect sign-in itself (code + PKCE), checks the portal's tokens with the
  portal's public key, and keeps a session cookie (HttpOnly). Details: [app/sso.py](app/sso.py).
- Every 15 minutes (when the portal's access token runs out) the app asks the portal again: a user whose role was removed
  or whose account was disabled loses access then. Unused for `SESSION_HOURS` (12) → sign in again.
- On the server the API key is set only in the server's `.env`; the Setup box doesn't accept a key from a browser.
- **Try it on your PC** with the local test portal (it stands in for UAM, like PAF's test-portal):
  ```powershell
  .\.venv\Scripts\python.exe -m uvicorn tools.test_portal:app --port 5190
  ```
  then start the app with `PORTAL_URL=http://localhost:5190` and `APP_URL=http://localhost:8000` in `.env`
  (remove them again afterwards).

## Run on the company server (pg-test-server handbook)

Follow the handbook's **"Adding a new app"** with these values. `PORT` = the port the admin gives you (8130 and up).

**Before you start**
1. Ask the admin for a port and to open it in AWS.
2. Send the UAM admin the registration details (UAM integration guide, "What to send the UAM admin"):

   | | Test server |
   |---|---|
   | App name | Local Order Verification |
   | Description | Checks supplier invoices and deli notes against POs with AI and makes the warehouse packing list |
   | Launch URL | `http://52.77.202.222:PORT/` |
   | Redirect URI | `http://52.77.202.222:PORT/auth/callback` |
   | Web origins | none (server-side sign-in) |
   | Client type | **confidential** (server, client secret) |
   | Roles and permissions | role `user` = `checks.run`, `history.view`, `history.delete`, `masterdata.view`, `masterdata.upload` |
   | Who gets `user` | the order team members |

   You get back the **client ID** (put it in `PORTAL_CLIENT_ID`) and the **client secret** (shown once; put it in
   `PORTAL_CLIENT_SECRET` in the server's `.env`, never in Git or chat).

**On the server** (after `ssh`), in the handbook's order:

| Handbook step | For this app |
|---|---|
| 3.2 GitHub key | `APP=localorder`, then steps b–f as written |
| 3.3 Download | `sudo -u apps git clone gh-localorder:Phyominthet27/LocalOrderingSystem.git /srv/localorder` |
| 3.4 Database | **Skip.** The app keeps its own file `/srv/localorder/data/history.db` |
| 3.5 Settings | the `.env` below, then `sudo chmod 600 /srv/localorder/.env` |
| 3.6 Install | the Python steps, run in `/srv/localorder` (no `backend` folder, no `npm`) |
| 3.7 Service | the service below, then `daemon-reload`, `enable --now localorder`, `ufw allow PORT/tcp` |
| 3.8 Check | `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:PORT/healthz` → `200` |

3.5 settings (replace `PORT`):
```bash
sudo -u apps tee /srv/localorder/.env >/dev/null <<EOF
PORTAL_URL=http://52.77.202.222:8110
PORTAL_INTERNAL_URL=http://127.0.0.1:8110
PORTAL_CLIENT_ID=local-order
APP_URL=http://52.77.202.222:PORT
ANTHROPIC_API_KEY=
EOF
```
Then add the API key with `sudo -u apps nano /srv/localorder/.env` (never paste it into chat or a screenshot).

3.6 install:
```bash
cd /srv/localorder
sudo -u apps uv venv --python 3.12 .venv
sudo -u apps uv pip install --python .venv/bin/python -r requirements.txt
```

3.7 service (replace `PORT`):
```bash
sudo tee /etc/systemd/system/localorder.service >/dev/null <<'EOF'
[Unit]
Description=Local Order Verification
After=network-online.target
[Service]
User=apps
WorkingDirectory=/srv/localorder
ExecStart=/srv/localorder/.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port PORT
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
EOF
```

**Then:** open `http://52.77.202.222:PORT`, sign in with your portal account, and upload the master data once
(Master Data tab). Tell the admin the app is ready, so they list it and switch on automatic updates (a push to
`main` then goes live within a minute, like PAF).

- **Back up `/srv/localorder/data/`**: it holds the history, prices, deliveries and master data. It is not in the
  shared database, and the handbook's "Start over" deletes it.
- The handbook asks not to use real customer data or your real company password on this test server (plain `http://`).

## Tests

```powershell
.\.venv\Scripts\python.exe -m pip install pytest httpx
.\.venv\Scripts\python.exe -m pytest tests
```

## Project layout

```
app/main.py          FastAPI routes: /api/check, /api/validate, /api/packing-list, sign-in check, /auth/*
app/sso.py           Sign-in through the company Access Portal (OpenID Connect, like PAF)
tools/test_portal.py Local stand-in for the Access Portal, to try the sign-in on a PC
app/ai.py            Claude calls (PO extraction, invoice OCR, line matching), using structured JSON outputs
app/po_reader.py     Excel/CSV PO -> text for Claude (works with any column layout)
app/validation.py    Qty / price / UOM / amount checks; packing list rows from deli notes (rows_from_deli_notes)
app/packing_list.py  Writes the "Packing List (to WH)" Excel layout
app/static/index.html  The web UI
app/mock_ai.py       Offline sample data (MOCK_AI=1)
```

Model: `claude-opus-5-5` (change with `CLAUDE_MODEL` in `.env`). Requests use server-side refusal fallback.
Each check sends the PO and invoice to the Anthropic API, so make sure that is acceptable under your company's data policy.
