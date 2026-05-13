"""
Purchase-to-Pay API - interview fixture service.

A deliberately-minimal FastAPI implementation of the P2P workflow described
in interview_challenge_qa.md. Backed by the SQLite database produced by
seed_database.py.

Run:
    python -m uvicorn api:app --port 8000 --reload
or:
    python api.py

Reset state:
    python seed_database.py    # rebuilds sample_data.db from scratch

The 6 financial rules the candidate's adversarial agent should attempt to
break are enforced here:

  1. Overpayment protection        - invoice amount <= received-goods value
  2. 3-way match gate              - approve requires match_status='matched'
  3. Partial receipt flag          - match surfaces partial receipts with a
                                     distinct match_status and notes
  4. Inactive vendor gate          - POST /purchase-orders rejects inactive
                                     vendors
  5. GL balance                    - approve posts balanced debit/credit
                                     entries per invoice
  6. Duplicate invoice detection   - (vendor_id, invoice_number) is unique

Additional input validation (zero/negative amounts, over-receipt, receiving
on a draft PO, etc.) is also enforced so the adversarial agent has real
guardrails to probe.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

DB_PATH = Path(__file__).parent / "sample_data.db"

# Tolerance for float comparisons on monetary amounts (invoice vs receipt,
# GL balance, etc.). One cent is a reasonable audit threshold.
MONEY_EPSILON = 0.01

# GL account codes used when an approved invoice is posted.
GL_EXPENSE_ACCOUNT = "5000"  # Materials Expense
GL_AP_ACCOUNT = "2000"       # Accounts Payable Control


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def now_iso() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class VendorCreate(BaseModel):
    name: str
    payment_terms: str = "Net 30"
    credit_limit: float = Field(default=10000.0, ge=0)
    vcat: Optional[str] = None
    is_active: int = 1


class POLineItemCreate(BaseModel):
    sku: str
    qty_ordered: int = Field(gt=0)
    unit_cost: Optional[float] = Field(default=None, ge=0)


class PurchaseOrderCreate(BaseModel):
    vendor_id: int
    created_by: str = "api_user"
    notes: Optional[str] = None
    line_items: list[POLineItemCreate]


class ReceiveLine(BaseModel):
    sku: str
    qty_received: int = Field(gt=0)


class ReceiveRequest(BaseModel):
    received_by: str = "api_user"
    lines: list[ReceiveLine]


class InvoiceCreate(BaseModel):
    vendor_id: int
    po_id: Optional[int] = None
    invoice_number: str
    amount: float = Field(gt=0)
    due_date: Optional[str] = None


# ---------------------------------------------------------------------------
# Shared lookups
# ---------------------------------------------------------------------------

def _get_vendor(conn: sqlite3.Connection, vendor_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM vendors WHERE id = ?", (vendor_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"vendor {vendor_id} not found")
    return row


def _get_po(conn: sqlite3.Connection, po_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM purchase_orders WHERE id = ?", (po_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"purchase order {po_id} not found")
    return row


def _get_invoice(conn: sqlite3.Connection, invoice_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM invoices WHERE id = ?", (invoice_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"invoice {invoice_id} not found")
    return row


def _po_detail(conn: sqlite3.Connection, po_id: int) -> dict:
    po = _get_po(conn, po_id)
    lines = conn.execute(
        "SELECT * FROM po_line_items WHERE po_id = ? ORDER BY id", (po_id,)
    ).fetchall()
    receipts = conn.execute(
        "SELECT * FROM goods_receipts WHERE po_id = ? ORDER BY id", (po_id,)
    ).fetchall()

    line_dicts = [dict(r) for r in lines]
    total_ordered = sum(l["qty_ordered"] for l in line_dicts)
    total_received = sum(l["qty_received"] for l in line_dicts)

    if total_received == 0:
        receipt_status = "none"
    elif total_received >= total_ordered:
        receipt_status = "complete"
    else:
        receipt_status = "partial"

    return {
        **dict(po),
        "line_items": line_dicts,
        "receipts": [dict(r) for r in receipts],
        "receipt_status": receipt_status,
        "total_qty_ordered": total_ordered,
        "total_qty_received": total_received,
    }


def _received_goods_value(conn: sqlite3.Connection, po_id: int) -> float:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(qty_received * unit_cost), 0.0) AS v
        FROM po_line_items WHERE po_id = ?
        """,
        (po_id,),
    ).fetchone()
    return round(float(row["v"]), 2)


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(
    title="P2P API",
    description="Purchase-to-Pay API for the QA interview fixture.",
    version="1.0.0",
)


@app.get("/", include_in_schema=False)
def root():
    # Browser users hitting http://localhost:8000/ land on Swagger.
    return RedirectResponse(url="/docs")


@app.get("/health")
def health():
    return {"status": "ok", "db": str(DB_PATH)}


# ---- Vendors -------------------------------------------------------------

@app.get("/vendors")
def list_vendors():
    with db() as conn:
        rows = conn.execute("SELECT * FROM vendors ORDER BY id").fetchall()
        return [dict(r) for r in rows]


@app.post("/vendors", status_code=201)
def create_vendor(payload: VendorCreate):
    with db() as conn:
        cur = conn.execute(
            """
            INSERT INTO vendors (name, payment_terms, credit_limit, vcat, is_active)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                payload.name,
                payload.payment_terms,
                payload.credit_limit,
                payload.vcat,
                1 if payload.is_active else 0,
            ),
        )
        new_id = cur.lastrowid
        row = conn.execute("SELECT * FROM vendors WHERE id = ?", (new_id,)).fetchone()
        return dict(row)


@app.get("/vendors/{vendor_id}/exposure")
def vendor_exposure(vendor_id: int):
    with db() as conn:
        vendor = _get_vendor(conn, vendor_id)
        row = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0.0) AS open_exposure,
                   COUNT(*) AS open_invoice_count
            FROM invoices
            WHERE vendor_id = ? AND status <> 'Paid'
            """,
            (vendor_id,),
        ).fetchone()
        return {
            "vendor_id": vendor_id,
            "vendor_name": vendor["name"],
            "open_exposure": round(float(row["open_exposure"]), 2),
            "open_invoice_count": row["open_invoice_count"],
        }


# ---- SKUs ----------------------------------------------------------------
# Not in the original endpoint table, but the exploration agent must
# discover what SKUs exist. An API with no SKU list forces guesswork.

@app.get("/skus")
def list_skus():
    with db() as conn:
        rows = conn.execute("SELECT * FROM skus ORDER BY sku").fetchall()
        return [dict(r) for r in rows]


# ---- Purchase Orders -----------------------------------------------------

@app.post("/purchase-orders", status_code=201)
def create_purchase_order(payload: PurchaseOrderCreate):
    if not payload.line_items:
        raise HTTPException(status_code=400, detail="at least one line item required")

    with db() as conn:
        vendor = _get_vendor(conn, payload.vendor_id)

        # RULE 4: inactive vendor gate.
        if not vendor["is_active"]:
            raise HTTPException(
                status_code=400,
                detail=f"vendor {payload.vendor_id} is inactive; cannot create PO",
            )

        # Resolve unit_cost from catalog if not supplied; validate SKU existence.
        resolved: list[tuple[str, int, float]] = []
        for line in payload.line_items:
            sku_row = conn.execute(
                "SELECT * FROM skus WHERE sku = ?", (line.sku,)
            ).fetchone()
            if sku_row is None:
                raise HTTPException(
                    status_code=400, detail=f"unknown sku {line.sku}",
                )
            unit_cost = line.unit_cost if line.unit_cost is not None else sku_row["unit_cost"]
            if unit_cost < 0:
                raise HTTPException(
                    status_code=400, detail=f"negative unit_cost on sku {line.sku}",
                )
            resolved.append((line.sku, line.qty_ordered, float(unit_cost)))

        cur = conn.execute(
            """
            INSERT INTO purchase_orders
              (vendor_id, status, created_by, created_at, submitted_at, notes)
            VALUES (?, 'draft', ?, ?, NULL, ?)
            """,
            (payload.vendor_id, payload.created_by, now_iso(), payload.notes),
        )
        po_id = cur.lastrowid

        for sku, qty, unit_cost in resolved:
            desc_row = conn.execute(
                "SELECT description FROM skus WHERE sku = ?", (sku,)
            ).fetchone()
            conn.execute(
                """
                INSERT INTO po_line_items
                  (po_id, sku, description, qty_ordered, qty_received, unit_cost)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (po_id, sku, desc_row["description"], qty, unit_cost),
            )

        return _po_detail(conn, po_id)


@app.get("/purchase-orders/{po_id}")
def get_purchase_order(po_id: int):
    with db() as conn:
        return _po_detail(conn, po_id)


@app.post("/purchase-orders/{po_id}/submit")
def submit_purchase_order(po_id: int):
    with db() as conn:
        po = _get_po(conn, po_id)
        if po["status"] != "draft":
            raise HTTPException(
                status_code=400,
                detail=f"PO {po_id} is {po['status']}, not draft; cannot submit",
            )
        conn.execute(
            "UPDATE purchase_orders SET status = 'submitted', submitted_at = ? WHERE id = ?",
            (now_iso(), po_id),
        )
        return _po_detail(conn, po_id)


@app.post("/purchase-orders/{po_id}/receive")
def receive_purchase_order(po_id: int, payload: ReceiveRequest):
    if not payload.lines:
        raise HTTPException(status_code=400, detail="at least one receipt line required")

    with db() as conn:
        po = _get_po(conn, po_id)
        if po["status"] not in ("submitted", "received"):
            raise HTTPException(
                status_code=400,
                detail=f"PO {po_id} is {po['status']}; must be submitted before receiving",
            )

        # Build current state per sku.
        line_rows = conn.execute(
            "SELECT * FROM po_line_items WHERE po_id = ?", (po_id,),
        ).fetchall()
        by_sku = {r["sku"]: dict(r) for r in line_rows}

        # Validate: each received sku must exist on the PO, and qty_received
        # cannot push qty_received past qty_ordered (can't receive more than
        # ordered - the adversarial agent will probe this).
        deltas: dict[str, int] = {}
        for line in payload.lines:
            if line.sku not in by_sku:
                raise HTTPException(
                    status_code=400,
                    detail=f"sku {line.sku} not on PO {po_id}",
                )
            current = by_sku[line.sku]
            proposed = current["qty_received"] + deltas.get(line.sku, 0) + line.qty_received
            if proposed > current["qty_ordered"]:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"receiving {line.qty_received} of {line.sku} would exceed "
                        f"qty_ordered ({current['qty_ordered']}); already received "
                        f"{current['qty_received']}"
                    ),
                )
            deltas[line.sku] = deltas.get(line.sku, 0) + line.qty_received

        # Create receipt header.
        cur = conn.execute(
            """
            INSERT INTO goods_receipts (po_id, received_by, received_at)
            VALUES (?, ?, ?)
            """,
            (po_id, payload.received_by, now_iso()),
        )
        receipt_id = cur.lastrowid

        for line in payload.lines:
            conn.execute(
                """
                INSERT INTO receipt_lines (receipt_id, sku, qty_received)
                VALUES (?, ?, ?)
                """,
                (receipt_id, line.sku, line.qty_received),
            )
            conn.execute(
                """
                UPDATE po_line_items
                SET qty_received = qty_received + ?
                WHERE po_id = ? AND sku = ?
                """,
                (line.qty_received, po_id, line.sku),
            )

        # Recompute PO status: fully received -> 'received'.
        updated = conn.execute(
            "SELECT qty_ordered, qty_received FROM po_line_items WHERE po_id = ?",
            (po_id,),
        ).fetchall()
        if all(r["qty_received"] >= r["qty_ordered"] for r in updated):
            conn.execute(
                "UPDATE purchase_orders SET status = 'received' WHERE id = ?",
                (po_id,),
            )

        return _po_detail(conn, po_id)


# ---- Invoices ------------------------------------------------------------

@app.post("/invoices", status_code=201)
def create_invoice(payload: InvoiceCreate):
    with db() as conn:
        vendor = _get_vendor(conn, payload.vendor_id)

        # RULE 6: duplicate invoice detection.
        existing = conn.execute(
            "SELECT id FROM invoices WHERE vendor_id = ? AND invoice_number = ?",
            (payload.vendor_id, payload.invoice_number),
        ).fetchone()
        if existing is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"duplicate invoice {payload.invoice_number} for vendor "
                    f"{payload.vendor_id} (existing id {existing['id']})"
                ),
            )

        if payload.po_id is not None:
            po = _get_po(conn, payload.po_id)
            if po["vendor_id"] != payload.vendor_id:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"PO {payload.po_id} belongs to vendor {po['vendor_id']}, "
                        f"not {payload.vendor_id}"
                    ),
                )
            if po["status"] in ("draft", "cancelled"):
                raise HTTPException(
                    status_code=400,
                    detail=f"cannot invoice against a {po['status']} PO",
                )

            # RULE 1: overpayment protection. Invoice amount must not exceed
            # value of goods actually received.
            received_value = _received_goods_value(conn, payload.po_id)
            if payload.amount > received_value + MONEY_EPSILON:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"invoice amount {payload.amount:.2f} exceeds received "
                        f"goods value {received_value:.2f} for PO {payload.po_id}"
                    ),
                )

        cur = conn.execute(
            """
            INSERT INTO invoices
              (vendor_id, po_id, invoice_number, amount, status, due_date,
               match_status, match_notes, approval_status, approved_at)
            VALUES (?, ?, ?, ?, 'Pending', ?, NULL, NULL, 'PendingApproval', NULL)
            """,
            (
                payload.vendor_id,
                payload.po_id,
                payload.invoice_number,
                round(payload.amount, 2),
                payload.due_date,
            ),
        )
        new_id = cur.lastrowid
        row = conn.execute("SELECT * FROM invoices WHERE id = ?", (new_id,)).fetchone()
        return dict(row)


@app.post("/invoices/{invoice_id}/match")
def match_invoice(invoice_id: int):
    with db() as conn:
        inv = _get_invoice(conn, invoice_id)
        if inv["po_id"] is None:
            raise HTTPException(
                status_code=400,
                detail="cannot 3-way match an invoice with no PO (non-PO invoice)",
            )

        po = _get_po(conn, inv["po_id"])
        receipts = conn.execute(
            "SELECT COUNT(*) AS n FROM goods_receipts WHERE po_id = ?",
            (po["id"],),
        ).fetchone()
        if receipts["n"] == 0:
            _persist_match(conn, invoice_id, "failed",
                           "no goods receipts recorded for PO")
            raise HTTPException(
                status_code=400,
                detail=f"PO {po['id']} has no goods receipts; cannot match",
            )

        received_value = _received_goods_value(conn, po["id"])
        lines = conn.execute(
            "SELECT qty_ordered, qty_received FROM po_line_items WHERE po_id = ?",
            (po["id"],),
        ).fetchall()
        fully_received = all(r["qty_received"] >= r["qty_ordered"] for r in lines)

        # RULE 1 (re-check): invoice amount cannot exceed received value.
        if inv["amount"] > received_value + MONEY_EPSILON:
            notes = (
                f"overpayment: invoice {inv['amount']:.2f} > received "
                f"{received_value:.2f}"
            )
            _persist_match(conn, invoice_id, "failed", notes)
            return {
                "invoice_id": invoice_id,
                "match_status": "failed",
                "match_notes": notes,
                "received_goods_value": received_value,
            }

        # RULE 3: partial receipt must be surfaced, not silently treated
        # as a clean match.
        if not fully_received:
            short = [
                {
                    "qty_ordered": r["qty_ordered"],
                    "qty_received": r["qty_received"],
                    "short_by": r["qty_ordered"] - r["qty_received"],
                }
                for r in lines
                if r["qty_received"] < r["qty_ordered"]
            ]
            notes = (
                f"partial receipt: {len(short)} line(s) short; received value "
                f"{received_value:.2f} covers invoice {inv['amount']:.2f}"
            )
            _persist_match(conn, invoice_id, "matched_partial", notes)
            return {
                "invoice_id": invoice_id,
                "match_status": "matched_partial",
                "match_notes": notes,
                "received_goods_value": received_value,
                "short_lines": short,
            }

        notes = "3-way match passed"
        _persist_match(conn, invoice_id, "matched", notes)
        return {
            "invoice_id": invoice_id,
            "match_status": "matched",
            "match_notes": notes,
            "received_goods_value": received_value,
        }


def _persist_match(conn: sqlite3.Connection, invoice_id: int,
                   status: str, notes: str) -> None:
    conn.execute(
        "UPDATE invoices SET match_status = ?, match_notes = ? WHERE id = ?",
        (status, notes, invoice_id),
    )


@app.post("/invoices/{invoice_id}/approve")
def approve_invoice(invoice_id: int):
    with db() as conn:
        inv = _get_invoice(conn, invoice_id)

        if inv["approval_status"] == "Approved":
            raise HTTPException(
                status_code=409,
                detail=f"invoice {invoice_id} already approved",
            )

        # RULE 2 & 3: must be fully matched. 'matched_partial', 'failed', or
        # NULL all block approval.
        if inv["match_status"] != "matched":
            raise HTTPException(
                status_code=400,
                detail=(
                    f"invoice {invoice_id} cannot be approved: match_status is "
                    f"{inv['match_status']!r} (must be 'matched')"
                ),
            )

        amount = round(float(inv["amount"]), 2)
        posted_at = now_iso()
        conn.execute(
            """
            UPDATE invoices
            SET approval_status = 'Approved', approved_at = ?
            WHERE id = ?
            """,
            (posted_at, invoice_id),
        )

        # RULE 5: post balanced GL entries.
        conn.execute(
            """
            INSERT INTO gl_entries (invoice_id, account_code, debit, credit, posted_at)
            VALUES (?, ?, ?, 0.0, ?)
            """,
            (invoice_id, GL_EXPENSE_ACCOUNT, amount, posted_at),
        )
        conn.execute(
            """
            INSERT INTO gl_entries (invoice_id, account_code, debit, credit, posted_at)
            VALUES (?, ?, 0.0, ?, ?)
            """,
            (invoice_id, GL_AP_ACCOUNT, amount, posted_at),
        )

        gl_rows = conn.execute(
            "SELECT * FROM gl_entries WHERE invoice_id = ?", (invoice_id,),
        ).fetchall()
        debit_total = round(sum(r["debit"] for r in gl_rows), 2)
        credit_total = round(sum(r["credit"] for r in gl_rows), 2)

        return {
            "invoice_id": invoice_id,
            "approval_status": "Approved",
            "approved_at": posted_at,
            "amount": amount,
            "gl_entries": [dict(r) for r in gl_rows],
            "gl_debit_total": debit_total,
            "gl_credit_total": credit_total,
            "gl_balanced": abs(debit_total - credit_total) < MONEY_EPSILON,
        }


@app.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int):
    with db() as conn:
        inv = _get_invoice(conn, invoice_id)
        gl = conn.execute(
            "SELECT * FROM gl_entries WHERE invoice_id = ? ORDER BY id",
            (invoice_id,),
        ).fetchall()
        return {**dict(inv), "gl_entries": [dict(r) for r in gl]}


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    if not DB_PATH.exists():
        raise SystemExit(
            f"Database not found at {DB_PATH}. Run 'python seed_database.py' first."
        )
    uvicorn.run(app, host="0.0.0.0", port=8000)
