from testapp import app
import io, os, treepoem, base64, firebase_admin, stripe
from datetime import datetime
from flask import request, send_file, jsonify, render_template_string
from firebase_admin import credentials, firestore
import pdfkit  # wkhtmltopdf が必要です
from PIL import Image
from dotenv import load_dotenv

# ── 初期化 ─────────────────────────────────────────────
load_dotenv()
cred_path = os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
cred      = credentials.Certificate(cred_path)
firebase_admin.initialize_app(cred)
db = firestore.client()

# ── テキスト部分のテンプレート ─────────────────────────────
template_str = """
{{ proprietor_name.center(48) }}
{{ ("Y-tunnus: " ~ business_id).center(48) }}
{{ address.center(48) }}
{{ (date ~ "   " ~ time).center(48) }}
----------------------------------------------
                                          EUR
{% for item in items %}
{{ item.title.ljust(30) }}{{ ("%0.2f" % (item.unit_price/100) ~ " " ~ item.vat).rjust(17) }}
{% if item.qty > 1 %}
{{ ("%d x %0.2f    EUR" % (item.qty, item.unit_price/100)).rjust(18) }}
{% endif %}
{% endfor %}
----------------------------------------------
{{ "YHTEENSÄ:".ljust(15) }}{{ ("%0.2f" % (total/100)).rjust(33) }}
----------------------------------------------
{{ "Alv%".ljust(10) }}{{ "Brutto".rjust(10) }}{{ "Netto".rjust(10) }}{{ "Vero".rjust(10) }}
{% for vat in vats %}
{{ vat.code.ljust(10) }}{{ ("%0.2f" % (vat.brutto/100)).rjust(10) }}{{ ("%0.2f" % (vat.netto/100)).rjust(10) }}{{ ("%0.2f" % (vat.tax/100)).rjust(10) }}
{% endfor %}
----------------------------------------------
{% for p in payments %}
Kortti:            {{ p.card_type }} ****{{ p.card_last4 }}
Maksun tila:       {{ p.payment_status }}
Varaus:            {{ "%.2f"|format(p.amount_authorized / 100) }} EUR
Veloitettu:        {{ "%.2f"|format(p.amount_captured / 100) }} EUR
----------------------------------------------
{% endfor %}
Vapautettava määrä: {{ "%.2f"|format(amount_released / 100) }} EUR

Kiitos käynnistä!
"""

@app.route("/api/receipt", methods=["GET"])
def generate_receipt():
    user_id  = request.args.get("userId")
    order_id = request.args.get("orderId")
    if not user_id or not order_id:
        return jsonify({"error": "Missing userId or orderId"}), 400

    # Firestore から注文データ取得
    order_doc = (
        db.collection("unknownusers")  # or "users"
          .document(user_id)
          .collection("orders")
          .document(order_id)
          .get()
    )
    if not order_doc.exists:
        return jsonify({"error": "Order not found"}), 404
    order = order_doc.to_dict()

    # ── items を組み立て（productId → title/price/vat 取得） ──
    raw_items = order.get("purchasedItems", [])
    items = []
    order_ts = order.get("createdAt")
    for p in raw_items:
        prod_ref  = db.collection("products").document(p["id"])
        prod_snap = prod_ref.get()
        if not prod_snap.exists:
            continue
        prod    = prod_snap.to_dict()
        title   = prod.get("title", "<Unknown>")
        vat      = prod.get("vat", "")
        # 有効価格履歴を取得
        hist_docs = (
            prod_ref.collection("priceHistory")
              .where("effectiveFrom", "<=", order_ts)
              .order_by("effectiveFrom", direction=firestore.Query.DESCENDING)
              .limit(10)
              .get()
        )
        unit_price = prod.get("currentPrice", 0)
        for hd in hist_docs:
            h = hd.to_dict()
            eff_from = h.get("effectiveFrom")
            eff_to   = h.get("effectiveTo")
            if eff_from <= order_ts and (eff_to is None or eff_to >= order_ts):
                unit_price = h.get("price", unit_price)
                break
        items.append({
            "title":      title,
            "unit_price": unit_price,
            "qty":        p.get("qty", 1),
            "vat":        vat
        })

    # ── PaymentIntent 情報取得 ──
    pi_stream = db.collection("unknownusers")\
                  .document(user_id)\
                  .collection("orders")\
                  .document(order_id)\
                  .collection("paymentIntents")\
                  .order_by("paymentCreatedAt")\
                  .stream()
    intents = [d.to_dict() for d in pi_stream]
    initial = intents[0] if len(intents) >= 1 else {}
    second  = intents[1] if len(intents) >= 2 else {}
    # ── VAT 計算 ──
    vat_rates = {"A": 0.255, "B": 0.14}
    vat_summary = {}
    for item in items:
        rate = vat_rates.get(item["vat"], 0)
        brutto = item["unit_price"] * item["qty"]
        netto = int(round(brutto / (1 + rate)))
        tax   = brutto - netto
        code  = item["vat"]
        if code not in vat_summary:
            vat_summary[code] = {
                "code":   code,
                "brutto": 0,
                "netto":  0,
                "tax":    0
            }
        vat_summary[code]["brutto"] += brutto
        vat_summary[code]["netto"]  += netto
        vat_summary[code]["tax"]    += tax

    # ── context に渡すために整形（文字列フォーマットはテンプレ内で行わず、数値のまま渡す） ──
    vats = sorted([
        {
            "code":   v["code"],
            "brutto": v["brutto"],
            "netto":  v["netto"],
            "tax":    v["tax"]
        }
        for v in vat_summary.values()
    ], key=lambda v: v["code"])

    # ── レシート用コンテキスト ──
    now = datetime.now()
    context = {
        "proprietor_name":   "Sciometa Oy",
        "business_id":       "3521767-2",
        "address":           order.get("location"),
        "date":              now.strftime("%Y-%m-%d"),
        "time":              now.strftime("%H:%M:%S"),
        "items":             items,
        "total":             order.get("totalAmount", 0),
        "vats":              list(vat_summary.values()),
    }
    context["payments"] = []
    total_authorized = 0

    for pi in intents:
        total_authorized += pi.get("amountAuthorized", 0)

        context["payments"].append({
            "card_type":      pi.get("cardType", "").upper(),
            "card_last4":     pi.get("cardLast4", ""),
            "payment_status": pi.get("paymentStatus", ""),
            "amount_authorized": pi.get("amountAuthorized", 0),
            "amount_captured":   pi.get("amountCaptured", 0),
        })

    context["amount_released"] = total_authorized - order.get("totalAmount", 0)
    
    # ── テキストレシートをレンダリング ──
    rendered_receipt = render_template_string(template_str, **context)

    # ── バーコード生成（Base64 埋め込み用） ──
    barcode_img = treepoem.generate_barcode("code128", order_id).convert("1")
    barcode_img = barcode_img.resize((400, 80), Image.LANCZOS)
    buffer = io.BytesIO()
    barcode_img.save(buffer, format="PNG")
    b64 = base64.b64encode(buffer.getvalue()).decode("ascii")
    data_uri = f"data:image/png;base64,{b64}"

    # ── HTML レシートの枠組み（Base64 データ URI 埋め込み） ──
    html_receipt = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8"/>
  <style>
    @page {{ size: 80mm 200mm; margin: 5mm; }}
    body {{
      font-family: "DejaVu Sans", monospace;
      font-size: 12pt;
      line-height: 1.2;
    }}
    .header {{
      font-size: 16pt;
      font-weight: bold;
      text-align: center;
      margin-bottom: 4mm;
    }}
    pre {{
      white-space: pre-wrap;
      word-wrap: break-word;
      font-size: 10pt;
      margin: 0;
    }}
    .barcode {{
      display: block;
      margin: 4mm auto;
      width: 60mm;
      height: auto;
    }}
    .receipt-id {{
      font-size: 8pt;
      text-align: center;
      margin-top: 2mm;
    }}
  </style>
</head>
<body>
  <div class="header">quikka</div>
  <pre>{rendered_receipt}</pre>
  <img src="{data_uri}" class="barcode" />
  <div class="receipt-id">{order_id}</div>
</body>
</html>"""

    # ── PDF 化 ──
    config = pdfkit.configuration(
        wkhtmltopdf=os.environ.get("WKHTMLTOPDF_PATH", "/usr/local/bin/wkhtmltopdf")
    )
    options = {
        "encoding":      "UTF-8",
        "page-width":    "80mm",
        "page-height":   "200mm",
        "margin-top":    "5mm",
        "margin-bottom": "5mm",
        "margin-left":   "0mm",
        "margin-right":  "0mm",
    }
    pdf_bytes = pdfkit.from_string(html_receipt, False, configuration=config, options=options)

    # ── PDF を返却 ──
    return send_file(
        io.BytesIO(pdf_bytes),
        mimetype="application/pdf",
        download_name=f"receipt_{order_id}.pdf"
    )
