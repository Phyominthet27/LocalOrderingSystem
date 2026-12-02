# Local Order Document Verification

A web app for the Order Management team. It checks a **Purchase Order (Excel)** against a
**supplier invoice (PDF or photo, printed or handwritten)** using Claude, then generates the
**Packing List (to WH)** Excel file in the same layout as `Sample Packing List Form to WH.xlsx`.

## Flow

1. **Upload**: the PO Excel file and one or more supplier invoice files (PDF/JPG/PNG, up to 10).
2. **Check with AI**: Claude reads both documents into structured data and matches each invoice
   line to its PO line, even when the supplier wording differs from the SAP description.
   Python then runs the checks below (all arithmetic is deterministic, not AI).
3. **Review and generate**: the packing list is pre-filled (SAP code and SAP description from the PO,
   MFG/EXP dates and cartons from the invoice, pcs = ctn × pack size). The user edits it, then downloads the Excel file.
   If any check **fails**, the user must tick a confirmation box before generating.

## Checks (MVP scope, mapped to the Local Order Automate modules)

| Module | Check | Result |
|---|---|---|
| 2 Product description matching | Invoice description vs **Supplier Product Description** and PO description vs **SAP Description** in the master data; AI matching when an item is not in the master data | master data says it is another SAP item = **fail**, not in master data = warn, not on PO = **fail** |
| 3 Document data extraction | Claude reads printed and handwritten invoices (English/Myanmar) | unclear lines flagged **warn** |
| 4 Price verification | First the invoice price must be the **same number** as one of the PO prices (per PCS or per CTN). Example: PO 680/PCS and 1000/CTN, invoice 680 → uses 680, basis PCS. If no number is equal and the pieces per carton is known, the price is compared through it: invoice 1,200/PCS × PcsPerCtn 30 = 36,000 = PO price per CTN → pass, basis PCS (half a kyat per piece allowed for a rounded piece price) | no equal / converted PO price = **fail** (`PRICE_TOLERANCE_PCT`, default 0) |
| 5 Qty reconciliation | Invoice qty vs PO qty **in the price-basis unit**; the other unit is converted with pieces per carton (PO 6.3 CTN × 30 = 189 PCS). "2 ctn + 20 pcs" on one line is read as one total | over-delivery = **fail**, partial = warn with balance |
| 6 Packing list validation & generation | Pack size, MFG/EXP dates, generates Excel. **Qty (Ctn) = whole cartons, Qty (Pcs) = only the loose pieces of a part carton** (6.3 CTN at 30/ctn → 6 and 9; exactly 6 CTN → 6 and blank) | |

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
1. **Invoice ⇄ deli note**: for every item both documents must show the same product and the same quantity
   (converted with pieces per carton when one is in PCS and the other in CTN). Results: Agree / Qty differs /
   Not on invoice / Not on deli note.
2. **Deduct from the PO**: only the items on which both documents agree are deducted. An item that differs is shown
   in red and **not deducted** until a corrected invoice or deli note is checked (re-checking the same deli note
   number replaces the earlier record).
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

## Tests

```powershell
.\.venv\Scripts\python.exe -m pip install pytest httpx
.\.venv\Scripts\python.exe -m pytest tests
```

## Project layout

```
app/main.py          FastAPI routes: /api/check, /api/validate, /api/packing-list
app/ai.py            Claude calls (PO extraction, invoice OCR, line matching), using structured JSON outputs
app/po_reader.py     Excel/CSV PO -> text for Claude (works with any column layout)
app/validation.py    Qty / price / UOM / amount checks and the packing list draft
app/packing_list.py  Writes the "Packing List (to WH)" Excel layout
app/static/index.html  The web UI
app/mock_ai.py       Offline sample data (MOCK_AI=1)
```

Model: `claude-opus-5-5` (change with `CLAUDE_MODEL` in `.env`). Requests use server-side refusal fallback.
Each check sends the PO and invoice to the Anthropic API, so make sure that is acceptable under your company's data policy.
