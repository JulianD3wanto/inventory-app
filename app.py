from datetime import datetime
from io import BytesIO

from flask import Flask, render_template, request, redirect, url_for, flash, send_file
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import or_

from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

app = Flask(__name__)
app.config["SECRET_KEY"] = "dev-secret-key-change-me"
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///inventory.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)  # ID Produk (auto)
    name = db.Column(db.String(120), nullable=False)  # Nama Produk
    description = db.Column(db.Text, nullable=True)  # Deskripsi Produk
    price = db.Column(db.Float, nullable=False)  # Harga
    stock = db.Column(db.Integer, nullable=False)  # Stock Barang
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # Tanggal Dibuat
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # Tanggal Diperbarui

    def to_row(self):
        return [
            self.id,
            self.name,
            self.description or "",
            self.price,
            self.stock,
            self.created_at.strftime("%Y-%m-%d %H:%M"),
            self.updated_at.strftime("%Y-%m-%d %H:%M"),
        ]


with app.app_context():
    db.create_all()


def parse_positive_int(value: str, field_name: str):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None, f"{field_name} harus berupa angka bulat."
    if n < 0:
        return None, f"{field_name} harus bilangan positif (>= 0)."
    return n, None


def parse_price(value: str):
    try:
        p = float(value)
    except (TypeError, ValueError):
        return None, "Harga harus berupa angka."
    if p < 0:
        return None, "Harga tidak boleh negatif."
    return p, None


def get_filtered_query(q: str):
    base = Product.query
    if q:
        like = f"%{q}%"
        base = base.filter(or_(Product.name.ilike(like), Product.description.ilike(like)))
    return base


def apply_sorting(query, sort_by: str, sort_dir: str):
    sort_map = {
        "id": Product.id,
        "name": Product.name,
        "description": Product.description,
        "price": Product.price,
        "stock": Product.stock,
        "created_at": Product.created_at,
        "updated_at": Product.updated_at,
    }
    col = sort_map.get(sort_by, Product.updated_at)
    direction = (sort_dir or "desc").lower()
    if direction == "asc":
        return query.order_by(col.asc())
    return query.order_by(col.desc())


@app.route("/")
def home():
    return redirect(url_for("products_list"))


# READ: list + search + pagination + sorting
@app.route("/products")
def products_list():
    q = request.args.get("q", "").strip()
    sort_by = request.args.get("sort_by", "updated_at")
    sort_dir = request.args.get("sort_dir", "desc")

    page = request.args.get("page", "1")
    per_page = request.args.get("per_page", "10")

    try:
        page = max(1, int(page))
    except ValueError:
        page = 1
    try:
        per_page = int(per_page)
        if per_page not in [5, 10, 20, 50, 100]:
            per_page = 10
    except ValueError:
        per_page = 10

    query = get_filtered_query(q)
    query = apply_sorting(query, sort_by, sort_dir)

    pagination = query.paginate(page=page, per_page=per_page, error_out=False)

    return render_template(
        "products_list.html",
        products=pagination.items,
        pagination=pagination,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
        per_page=per_page,
    )


# CREATE: form tambah produk + validasi
@app.route("/products/new", methods=["GET", "POST"])
def product_create():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        price_raw = request.form.get("price", "").strip()
        stock_raw = request.form.get("stock", "").strip()

        errors = []

        if not name:
            errors.append("Nama produk wajib diisi.")

        price, err = parse_price(price_raw)
        if err:
            errors.append(err)

        stock, err = parse_positive_int(stock_raw, "Stok")
        if err:
            errors.append(err)

        if errors:
            for e in errors:
                flash(e, "danger")
            # re-render with old values
            return render_template(
                "product_form.html",
                mode="create",
                product={
                    "name": name,
                    "description": description,
                    "price": price_raw,
                    "stock": stock_raw,
                },
            )

        now = datetime.utcnow()
        product = Product(
            name=name,
            description=description,
            price=price,
            stock=stock,
            created_at=now,
            updated_at=now,
        )
        db.session.add(product)
        db.session.commit()
        flash("Produk berhasil ditambahkan.", "success")
        return redirect(url_for("products_list"))

    return render_template("product_form.html", mode="create", product=None)


# UPDATE: form edit memuat data sebelum + validasi
@app.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
def product_edit(product_id: int):
    product = Product.query.get_or_404(product_id)

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        price_raw = request.form.get("price", "").strip()
        stock_raw = request.form.get("stock", "").strip()

        errors = []

        if not name:
            errors.append("Nama produk wajib diisi.")

        price, err = parse_price(price_raw)
        if err:
            errors.append(err)

        stock, err = parse_positive_int(stock_raw, "Stok")
        if err:
            errors.append(err)

        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template(
                "product_form.html",
                mode="edit",
                product={
                    "id": product.id,
                    "name": name,
                    "description": description,
                    "price": price_raw,
                    "stock": stock_raw,
                    "created_at": product.created_at,
                    "updated_at": product.updated_at,
                },
            )

        product.name = name
        product.description = description
        product.price = price
        product.stock = stock
        product.updated_at = datetime.utcnow()

        db.session.commit()
        flash("Produk berhasil diperbarui.", "success")
        return redirect(url_for("products_list"))

    return render_template("product_form.html", mode="edit", product=product)


# DELETE: konfirmasi sebelum hapus
@app.route("/products/<int:product_id>/delete", methods=["POST"])
def product_delete(product_id: int):
    product = Product.query.get_or_404(product_id)
    db.session.delete(product)
    db.session.commit()
    flash("Produk berhasil dihapus.", "success")
    return redirect(url_for("products_list"))


def get_export_rows(q: str, sort_by: str, sort_dir: str):
    query = get_filtered_query(q)
    query = apply_sorting(query, sort_by, sort_dir)
    return query.all()


# EXPORT XLSX
@app.route("/export/xlsx")
def export_xlsx():
    q = request.args.get("q", "").strip()
    sort_by = request.args.get("sort_by", "updated_at")
    sort_dir = request.args.get("sort_dir", "desc")

    products = get_export_rows(q, sort_by, sort_dir)

    wb = Workbook()
    ws = wb.active
    ws.title = "Products"

    headers = ["ID", "Nama", "Deskripsi", "Harga", "Stok", "Tanggal Dibuat", "Tanggal Diperbarui"]
    ws.append(headers)

    for p in products:
        ws.append(p.to_row())

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)

    filename = f"products_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(
        bio,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# EXPORT PDF (ReportLab)
@app.route("/export/pdf")
def export_pdf():
    q = request.args.get("q", "").strip()
    sort_by = request.args.get("sort_by", "updated_at")
    sort_dir = request.args.get("sort_dir", "desc")

    products = get_export_rows(q, sort_by, sort_dir)

    bio = BytesIO()
    c = canvas.Canvas(bio, pagesize=A4)
    width, height = A4

    y = height - 40
    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, y, "Daftar Produk (Inventory)")
    y -= 25

    c.setFont("Helvetica", 9)
    c.drawString(40, y, f"Filter: {q or '-'} | Sort: {sort_by} {sort_dir}")
    y -= 20

    # Header
    c.setFont("Helvetica-Bold", 9)
    cols = ["ID", "Nama", "Harga", "Stok", "Updated"]
    x_positions = [40, 80, 330, 390, 440]
    for x, col in zip(x_positions, cols):
        c.drawString(x, y, col)
    y -= 12
    c.setFont("Helvetica", 9)

    # Rows (simple list, wrap page when needed)
    for p in products:
        if y < 60:
            c.showPage()
            y = height - 40
            c.setFont("Helvetica-Bold", 9)
            for x, col in zip(x_positions, cols):
                c.drawString(x, y, col)
            y -= 12
            c.setFont("Helvetica", 9)

        c.drawString(x_positions[0], y, str(p.id))
        c.drawString(x_positions[1], y, (p.name[:35] + "…") if len(p.name) > 36 else p.name)
        c.drawRightString(x_positions[2] + 40, y, f"{p.price:,.2f}")
        c.drawRightString(x_positions[3] + 30, y, str(p.stock))
        c.drawString(x_positions[4], y, p.updated_at.strftime("%Y-%m-%d"))
        y -= 12

    c.showPage()
    c.save()
    bio.seek(0)

    filename = f"products_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.pdf"
    return send_file(bio, as_attachment=True, download_name=filename, mimetype="application/pdf")


if __name__ == "__main__":
    app.run(debug=True)