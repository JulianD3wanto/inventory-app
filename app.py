from datetime import datetime
from functools import wraps
from io import BytesIO
import os
import secrets
from urllib.parse import urlparse

from flask import Flask, render_template, request, redirect, url_for, flash, send_file, session
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import or_, func, inspect, text
from werkzeug.security import check_password_hash, generate_password_hash

from ai_assistant import AssistantNotConfigured, run_assistant

from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

DEFAULT_MIN_STOCK = 5

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-key-change-me")
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///inventory.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("FLASK_ENV") == "production"

db = SQLAlchemy(app)


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), nullable=False, unique=True, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    avatar = db.Column(db.String(500), nullable=True)
    organization = db.Column(db.String(160), nullable=True)
    phone = db.Column(db.String(40), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    products = db.relationship("Product", backref="owner", lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class ProductMeta(db.Model):
    __tablename__ = "product_meta"

    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), primary_key=True)
    category = db.Column(db.String(80), nullable=True)
    min_stock = db.Column(db.Integer, nullable=False, default=DEFAULT_MIN_STOCK)
    archived_at = db.Column(db.DateTime, nullable=True)


class StockMovement(db.Model):
    __tablename__ = "stock_movements"

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False, index=True)
    delta = db.Column(db.Integer, nullable=False)
    note = db.Column(db.String(200), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)  # ID Produk (auto)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    name = db.Column(db.String(120), nullable=False)  # Nama Produk
    description = db.Column(db.Text, nullable=True)  # Deskripsi Produk
    price = db.Column(db.Float, nullable=False)  # Harga
    stock = db.Column(db.Integer, nullable=False)  # Stock Barang
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # Tanggal Dibuat
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)  # Tanggal Diperbarui

    meta = db.relationship("ProductMeta", uselist=False, backref="product")
    movements = db.relationship(
        "StockMovement",
        backref="product",
        cascade="all, delete-orphan",
        order_by="StockMovement.created_at.desc()",
    )

    @property
    def min_stock(self):
        return self.meta.min_stock if self.meta else DEFAULT_MIN_STOCK

    @property
    def category(self):
        return self.meta.category if self.meta else None

    @property
    def is_archived(self):
        return bool(self.meta and self.meta.archived_at)

    @property
    def stock_status(self):
        if self.stock <= 0:
            return "out"
        if self.stock <= self.min_stock:
            return "low"
        return "normal"

    def to_row(self):
        return [
            self.id,
            self.name,
            self.category or "",
            self.description or "",
            self.price,
            self.stock,
            self.min_stock,
            self.created_at.strftime("%Y-%m-%d %H:%M"),
            self.updated_at.strftime("%Y-%m-%d %H:%M"),
        ]


with app.app_context():
    db.create_all()
    inspector = inspect(db.engine)
    product_columns = {column["name"] for column in inspector.get_columns("products")}
    if "user_id" not in product_columns:
        with db.engine.begin() as connection:
            connection.execute(text("ALTER TABLE products ADD COLUMN user_id INTEGER"))
        db.session.expire_all()


def current_user():
    user_id = session.get("user_id")
    return db.session.get(User, user_id) if user_id else None


@app.context_processor
def inject_current_user():
    return {"current_user": current_user()}


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            flash("Silakan login untuk mengakses halaman tersebut.", "warning")
            return redirect(url_for("login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapped


def safe_next_url(value):
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc or not value.startswith("/"):
        return None
    return value


def ensure_legacy_owner(user):
    Product.query.filter(Product.user_id.is_(None)).update({Product.user_id: user.id})
    db.session.commit()


def ensure_meta(product: Product) -> ProductMeta:
    if product.meta is None:
        product.meta = ProductMeta(min_stock=DEFAULT_MIN_STOCK)
        db.session.flush()
    return product.meta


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


def parse_min_stock(value: str):
    if not value.strip():
        return DEFAULT_MIN_STOCK, None
    return parse_positive_int(value, "Min stok")


@app.template_filter("rupiah")
def format_rupiah(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return value
    s = f"{v:,.2f}"
    s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    if s.endswith(",00"):
        s = s[:-3]
    return f"Rp {s}"


@app.template_filter("timeago")
def timeago(dt):
    if not dt:
        return "-"
    diff = datetime.utcnow() - dt
    s = int(diff.total_seconds())
    if s < 60:
        return "baru saja"
    m = s // 60
    if m < 60:
        return f"{m} menit lalu"
    h = m // 60
    if h < 24:
        return f"{h} jam lalu"
    d = h // 24
    if d < 30:
        return f"{d} hari lalu"
    return dt.strftime("%d %b %Y")


def get_filtered_query(q: str):
    base = Product.query.outerjoin(ProductMeta).filter(Product.user_id == session["user_id"])
    if q:
        like = f"%{q}%"
        base = base.filter(or_(Product.name.ilike(like), Product.description.ilike(like)))
    return base


def apply_view_filter(query, view: str):
    if view == "archived":
        return query.filter(ProductMeta.archived_at.isnot(None))
    return query.filter(ProductMeta.archived_at.is_(None))


def apply_category_filter(query, category: str):
    if category:
        return query.filter(ProductMeta.category == category)
    return query


def apply_status_filter(query, status: str):
    if status == "out":
        return query.filter(Product.stock == 0)
    if status == "low":
        return query.filter(
            Product.stock > 0,
            Product.stock <= db.func.coalesce(ProductMeta.min_stock, DEFAULT_MIN_STOCK),
        )
    if status == "normal":
        return query.filter(Product.stock > db.func.coalesce(ProductMeta.min_stock, DEFAULT_MIN_STOCK))
    return query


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


def get_categories():
    rows = (
        ProductMeta.query.join(Product)
        .with_entities(ProductMeta.category)
        .filter(
            Product.user_id == session["user_id"],
            ProductMeta.category.isnot(None),
            ProductMeta.category != "",
        )
        .distinct()
        .order_by(ProductMeta.category.asc())
        .all()
    )
    return [r[0] for r in rows]


def validate_email(value):
    return value and "@" in value and "." in value.rsplit("@", 1)[-1]


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if current_user():
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirmation = request.form.get("confirmation", "")
        errors = []
        if not name:
            errors.append("Nama wajib diisi.")
        if not validate_email(email):
            errors.append("Format email tidak valid.")
        if len(password) < 8:
            errors.append("Password minimal 8 karakter.")
        if password != confirmation:
            errors.append("Konfirmasi password tidak cocok.")
        if User.query.filter(func.lower(User.email) == email).first():
            errors.append("Email sudah terdaftar.")
        if errors:
            for error in errors:
                flash(error, "danger")
            return render_template("signup.html", form=request.form)
        user = User(name=name, email=email)
        user.set_password(password)
        db.session.add(user)
        db.session.flush()
        if User.query.count() == 1:
            ensure_legacy_owner(user)
        db.session.commit()
        flash("Akun berhasil dibuat. Silakan login.", "success")
        return redirect(url_for("login"))
    return render_template("signup.html", form={})


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user():
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter(func.lower(User.email) == email).first()
        if not user or not user.check_password(password):
            flash("Email atau password salah.", "danger")
            return render_template("login.html", form=request.form)
        session.clear()
        session["user_id"] = user.id
        return redirect(safe_next_url(request.args.get("next")) or url_for("dashboard"))
    return render_template("login.html", form={})


@app.post("/logout")
def logout():
    session.clear()
    flash("Anda telah logout.", "success")
    return redirect(url_for("landing_page"))


def local_assistant_answer(message, execute_tool):
    text = message.lower().strip()
    summary_words = ("total", "jumlah", "berapa", "nilai inventory", "nilai inventori", "ringkasan")
    if any(word in text for word in summary_words) and any(word in text for word in ("stok", "unit", "produk", "inventory", "inventori")):
        data = execute_tool("get_inventory_summary", {})
        return (f"Ringkasan inventory Anda:\n• Produk aktif: {data['total_products']}\n• Total unit stok: {data['total_units']}\n• Nilai inventory: {format_rupiah(data['inventory_value'])}\n• Stok menipis: {data['low_stock']}\n• Stok habis: {data['out_of_stock']}")
    if any(word in text for word in ("menipis", "hampir habis", "stok rendah")):
        rows = execute_tool("search_products", {"query": "", "status": "low", "category": ""})
        if not rows:
            return "Tidak ada produk dengan stok menipis saat ini."
        return "Produk dengan stok menipis:\n" + "\n".join(f"• {p['name']}: {p['stock']} / minimum {p['min_stock']}" for p in rows)
    if "habis" in text or "out of stock" in text:
        rows = execute_tool("search_products", {"query": "", "status": "out", "category": ""})
        if not rows:
            return "Tidak ada produk yang stoknya habis saat ini."
        return "Produk yang stoknya habis:\n" + "\n".join(f"• {p['name']}" for p in rows)
    return None


@app.post("/api/assistant/chat")
@login_required
def assistant_chat():
    payload = request.get_json(silent=True) or {}
    message = payload.get("message", "")
    history = payload.get("history", [])
    if not isinstance(message, str) or not message.strip() or len(message) > 1000:
        return {"error": "Pesan harus berupa teks 1-1000 karakter."}, 400
    if not isinstance(history, list):
        history = []

    user_id = session["user_id"]

    def execute_tool(name, inputs):
        query = Product.query.outerjoin(ProductMeta).filter(Product.user_id == user_id)
        if name == "get_inventory_summary":
            active = ProductMeta.archived_at.is_(None)
            return {
                "total_products": query.filter(active).count(),
                "total_units": query.with_entities(db.func.coalesce(db.func.sum(Product.stock), 0)).filter(active).scalar(),
                "inventory_value": query.with_entities(db.func.coalesce(db.func.sum(Product.price * Product.stock), 0.0)).filter(active).scalar(),
                "low_stock": query.filter(active, Product.stock > 0, Product.stock <= db.func.coalesce(ProductMeta.min_stock, DEFAULT_MIN_STOCK)).count(),
                "out_of_stock": query.filter(active, Product.stock == 0).count(),
            }
        if name == "search_products":
            q = (inputs.get("query") or "").strip()
            result = query.filter(ProductMeta.archived_at.is_(None))
            if q:
                like = f"%{q}%"
                result = result.filter(or_(Product.name.ilike(like), Product.description.ilike(like), ProductMeta.category.ilike(like)))
            if inputs.get("status") in ("normal", "low", "out"):
                result = apply_status_filter(result, inputs["status"])
            if inputs.get("category"):
                result = result.filter(ProductMeta.category == inputs["category"])
            return [{"id": p.id, "name": p.name, "category": p.category, "stock": p.stock, "min_stock": p.min_stock, "status": p.stock_status} for p in result.order_by(Product.name.asc()).limit(30).all()]
        if name in ("get_product_stock", "get_stock_history"):
            value = (inputs.get("product") or "").strip()
            product = query.filter(ProductMeta.archived_at.is_(None)).filter(or_(Product.name.ilike(value), Product.id == int(value) if value.isdigit() else Product.id == -1)).first()
            if not product:
                return {"error": "Produk tidak ditemukan."}
            if name == "get_product_stock":
                return {"id": product.id, "name": product.name, "category": product.category, "stock": product.stock, "min_stock": product.min_stock, "status": product.stock_status, "price": product.price}
            limit = min(max(int(inputs.get("limit", 10)), 1), 20)
            return [{"delta": m.delta, "note": m.note, "created_at": m.created_at.strftime("%Y-%m-%d %H:%M")} for m in product.movements[:limit]]
        raise ValueError("Unknown assistant tool")

    try:
        local_answer = local_assistant_answer(message.strip(), execute_tool)
        if local_answer:
            return {"answer": local_answer}
        answer = run_assistant(message.strip(), history, execute_tool)
        if not answer:
            return {"answer": "Saya belum mendapatkan jawaban. Coba gunakan nama produk yang lebih spesifik."}
    except AssistantNotConfigured:
        return {"error": "AI Assistant belum dikonfigurasi. Tambahkan ANTHROPIC_API_KEY di environment."}, 503
    except Exception:
        app.logger.exception("assistant request failed")
        return {"error": "AI Assistant sedang mengalami gangguan. Silakan coba lagi."}, 502
    return {"answer": answer}


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    user = current_user()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        if not name or not validate_email(email):
            flash("Nama dan email wajib diisi dengan benar.", "danger")
        elif User.query.filter(func.lower(User.email) == email, User.id != user.id).first():
            flash("Email sudah digunakan user lain.", "danger")
        else:
            user.name = name
            user.email = email
            user.avatar = request.form.get("avatar", "").strip() or None
            user.organization = request.form.get("organization", "").strip() or None
            user.phone = request.form.get("phone", "").strip() or None
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirmation = request.form.get("password_confirmation", "")
            if new_password:
                if not user.check_password(current_password):
                    flash("Password saat ini salah.", "danger")
                    return render_template("profile.html", user=user)
                if len(new_password) < 8 or new_password != confirmation:
                    flash("Password baru minimal 8 karakter dan konfirmasinya harus cocok.", "danger")
                    return render_template("profile.html", user=user)
                user.set_password(new_password)
            user.updated_at = datetime.utcnow()
            db.session.commit()
            flash("Profile berhasil diperbarui.", "success")
            return redirect(url_for("profile"))
    return render_template("profile.html", user=user)


@app.route("/")
def landing_page():
    base = Product.query.outerjoin(ProductMeta)
    active = ProductMeta.archived_at.is_(None)
    user_id = session.get("user_id")
    scope = Product.user_id == user_id if user_id else Product.id == -1
    total_products = base.filter(active, scope).count()
    total_units = base.with_entities(db.func.coalesce(db.func.sum(Product.stock), 0)).filter(active, scope).scalar()
    inventory_value = base.with_entities(db.func.coalesce(db.func.sum(Product.price * Product.stock), 0.0)).filter(active, scope).scalar()
    return render_template("landing.html", title="Inventory yang lebih teratur", landing_metrics={"products": total_products, "units": total_units or 0, "value": inventory_value or 0.0})


@app.route("/favicon.svg")
def favicon():
    return send_file(
        os.path.join(app.static_folder, "favicon.svg"),
        mimetype="image/svg+xml",
        max_age=86400,
    )


@app.route("/dashboard")
@login_required
def dashboard():
    base = Product.query.outerjoin(ProductMeta).filter(Product.user_id == session["user_id"])
    active = ProductMeta.archived_at.is_(None)

    total_products = base.filter(active).count()
    total_units = (
        base.with_entities(db.func.coalesce(db.func.sum(Product.stock), 0))
        .filter(active)
        .scalar()
    )
    inventory_value = (
        base.with_entities(db.func.coalesce(db.func.sum(Product.price * Product.stock), 0.0))
        .filter(active)
        .scalar()
    )
    low_stock_count = (
        base.filter(active, Product.stock <= db.func.coalesce(ProductMeta.min_stock, DEFAULT_MIN_STOCK))
        .count()
    )

    low_products = (
        base.filter(active, Product.stock <= db.func.coalesce(ProductMeta.min_stock, DEFAULT_MIN_STOCK))
        .order_by(Product.stock.asc(), Product.updated_at.desc())
        .limit(8)
        .all()
    )
    recent_products = (
        base.filter(active).order_by(Product.updated_at.desc()).limit(6).all()
    )

    return render_template(
        "dashboard.html",
        title="Dashboard",
        total_products=total_products,
        total_units=total_units,
        inventory_value=inventory_value or 0.0,
        low_stock_count=low_stock_count,
        low_products=low_products,
        recent_products=recent_products,
    )


# READ: list + search + filter + pagination + sorting
@app.route("/products")
@login_required
def products_list():
    q = request.args.get("q", "").strip()
    sort_by = request.args.get("sort_by", "updated_at")
    sort_dir = request.args.get("sort_dir", "desc")
    category = request.args.get("category", "").strip()
    status = request.args.get("status", "").strip()
    view = request.args.get("view", "active")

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
    query = apply_view_filter(query, view)
    query = apply_category_filter(query, category)
    query = apply_status_filter(query, status)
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
        category=category,
        status=status,
        view=view,
        categories=get_categories(),
    )


# CREATE: form tambah produk + validasi
@app.route("/products/new", methods=["GET", "POST"])
@login_required
def product_create():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        category = request.form.get("category", "").strip()
        price_raw = request.form.get("price", "").strip()
        stock_raw = request.form.get("stock", "").strip()
        min_stock_raw = request.form.get("min_stock", "").strip()

        errors = []

        if not name:
            errors.append("Nama produk wajib diisi.")

        price, err = parse_price(price_raw)
        if err:
            errors.append(err)

        stock, err = parse_positive_int(stock_raw, "Stok")
        if err:
            errors.append(err)

        min_stock, err = parse_min_stock(min_stock_raw)
        if err:
            errors.append(err)

        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template(
                "product_form.html",
                mode="create",
                categories=get_categories(),
                product={
                    "name": name,
                    "description": description,
                    "category": category,
                    "price": price_raw,
                    "stock": stock_raw,
                    "min_stock": min_stock_raw,
                },
            )

        now = datetime.utcnow()
        product = Product(
            user_id=session["user_id"],
            name=name,
            description=description,
            price=price,
            stock=stock,
            created_at=now,
            updated_at=now,
        )
        db.session.add(product)
        db.session.flush()
        product.meta = ProductMeta(category=category or None, min_stock=min_stock)
        if stock > 0:
            product.movements.append(StockMovement(delta=stock, note="Stok awal"))
        db.session.commit()
        flash("Produk berhasil ditambahkan.", "success")
        return redirect(url_for("products_list"))

    return render_template("product_form.html", mode="create", product=None, categories=get_categories())


# READ: detail produk + riwayat stok
@app.route("/products/<int:product_id>")
@login_required
def product_detail(product_id: int):
    product = Product.query.filter_by(id=product_id, user_id=session["user_id"]).first_or_404()
    movements = product.movements[:20]
    return render_template("product_detail.html", title=product.name, product=product, movements=movements)


# UPDATE: form edit memuat data sebelum + validasi
@app.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
@login_required
def product_edit(product_id: int):
    product = Product.query.filter_by(id=product_id, user_id=session["user_id"]).first_or_404()

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()
        category = request.form.get("category", "").strip()
        price_raw = request.form.get("price", "").strip()
        stock_raw = request.form.get("stock", "").strip()
        min_stock_raw = request.form.get("min_stock", "").strip()

        errors = []

        if not name:
            errors.append("Nama produk wajib diisi.")

        price, err = parse_price(price_raw)
        if err:
            errors.append(err)

        stock, err = parse_positive_int(stock_raw, "Stok")
        if err:
            errors.append(err)

        min_stock, err = parse_min_stock(min_stock_raw)
        if err:
            errors.append(err)

        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template(
                "product_form.html",
                mode="edit",
                categories=get_categories(),
                product={
                    "id": product.id,
                    "name": name,
                    "description": description,
                    "category": category,
                    "price": price_raw,
                    "stock": stock_raw,
                    "min_stock": min_stock_raw,
                    "created_at": product.created_at,
                    "updated_at": product.updated_at,
                },
            )

        old_stock = product.stock
        product.name = name
        product.description = description
        product.price = price
        product.stock = stock
        product.updated_at = datetime.utcnow()

        meta = ensure_meta(product)
        meta.category = category or None
        meta.min_stock = min_stock

        if stock != old_stock:
            product.movements.append(
                StockMovement(delta=stock - old_stock, note="Penyesuaian manual")
            )

        db.session.commit()
        flash("Produk berhasil diperbarui.", "success")
        return redirect(url_for("products_list"))

    return render_template("product_form.html", mode="edit", product=product, categories=get_categories())


# STOCK: penyesuaian stok dengan catatan (audit)
@app.route("/products/<int:product_id>/stock", methods=["POST"])
@login_required
def product_stock_adjust(product_id: int):
    product = Product.query.filter_by(id=product_id, user_id=session["user_id"]).first_or_404()

    direction = request.form.get("direction", "in")
    qty, err = parse_positive_int(request.form.get("qty"), "Jumlah")
    note = request.form.get("note", "").strip()

    errors = []
    if err:
        errors.append(err)
    if direction not in ("in", "out"):
        errors.append("Arah penyesuaian tidak valid.")

    if not errors:
        delta = qty if direction == "in" else -qty
        if product.stock + delta < 0:
            errors.append(f"Stok tidak boleh negatif. Stok saat ini {product.stock}.")
        else:
            product.stock += delta
            product.updated_at = datetime.utcnow()
            ensure_meta(product)
            product.movements.append(
                StockMovement(
                    delta=delta,
                    note=note or ("Stok masuk" if direction == "in" else "Stok keluar"),
                )
            )
            db.session.commit()
            verb = "ditambah" if direction == "in" else "dikurangi"
            flash(f"Stok {product.name} {verb} {qty} unit.", "success")
            return redirect(url_for("product_detail", product_id=product.id))

    for e in errors:
        flash(e, "danger")
    return redirect(url_for("product_detail", product_id=product.id))


# ARCHIVE: sembunyikan produk tanpa menghapus data
@app.route("/products/<int:product_id>/archive", methods=["POST"])
@login_required
def product_archive(product_id: int):
    product = Product.query.filter_by(id=product_id, user_id=session["user_id"]).first_or_404()
    meta = ensure_meta(product)
    meta.archived_at = datetime.utcnow()
    db.session.commit()
    flash(f"Produk \"{product.name}\" diarsipkan.", "success")
    return redirect(url_for("products_list"))


@app.route("/products/<int:product_id>/restore", methods=["POST"])
@login_required
def product_restore(product_id: int):
    product = Product.query.filter_by(id=product_id, user_id=session["user_id"]).first_or_404()
    if product.meta:
        product.meta.archived_at = None
        db.session.commit()
    flash(f"Produk \"{product.name}\" dipulihkan.", "success")
    return redirect(url_for("products_list"))


def get_export_rows(q: str, sort_by: str, sort_dir: str, category: str, status: str, view: str):
    query = get_filtered_query(q)
    query = apply_view_filter(query, view)
    query = apply_category_filter(query, category)
    query = apply_status_filter(query, status)
    return apply_sorting(query, sort_by, sort_dir).all()


def get_export_filters():
    return {
        "q": request.args.get("q", "").strip(),
        "sort_by": request.args.get("sort_by", "updated_at"),
        "sort_dir": request.args.get("sort_dir", "desc"),
        "category": request.args.get("category", "").strip(),
        "status": request.args.get("status", "").strip(),
        "view": request.args.get("view", "active"),
    }


# EXPORT XLSX
@app.route("/export/xlsx")
@login_required
def export_xlsx():
    f = get_export_filters()
    products = get_export_rows(**f)

    wb = Workbook()
    ws = wb.active
    ws.title = "Products"

    headers = [
        "ID", "Nama", "Kategori", "Deskripsi", "Harga", "Stok",
        "Min Stok", "Tanggal Dibuat", "Tanggal Diperbarui",
    ]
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
@login_required
def export_pdf():
    f = get_export_filters()
    products = get_export_rows(**f)

    bio = BytesIO()
    c = canvas.Canvas(bio, pagesize=A4)
    width, height = A4

    y = height - 40
    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, y, "Daftar Produk (Inventory)")
    y -= 25

    c.setFont("Helvetica", 9)
    c.drawString(40, y, f"Filter: {f['q'] or '-'} | Sort: {f['sort_by']} {f['sort_dir']}")
    y -= 20

    c.setFont("Helvetica-Bold", 9)
    cols = ["ID", "Nama", "Harga", "Stok", "Updated"]
    x_positions = [40, 80, 330, 390, 440]
    for x, col in zip(x_positions, cols):
        c.drawString(x, y, col)
    y -= 12
    c.setFont("Helvetica", 9)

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