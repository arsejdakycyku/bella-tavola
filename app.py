
import os
import sqlite3
import uuid
from datetime import datetime, date, timedelta
from functools import wraps

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify
)
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename


# ==========================================
# APPLICATION
# ==========================================

app = Flask(__name__)

app.secret_key = os.environ.get("SECRET_KEY")

if not app.secret_key:
    raise RuntimeError("SECRET_KEY environment variable is not set.")

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)


# ==========================================
# CONFIGURATION
# ==========================================

UPLOAD_FOLDER = os.path.join(
    app.root_path, "static", "uploads"
)

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

ALLOWED_CATEGORIES = {
    "Starters",
    "Main Courses",
    "Desserts",
    "Drinks"
}

app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

os.makedirs(UPLOAD_FOLDER, exist_ok=True)

DATABASE = os.path.join(app.root_path, "database.db")

print("DATABASE PATH:", DATABASE)

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD_HASH = os.environ.get("ADMIN_PASSWORD_HASH", "")


# ==========================================
# CHECK IMAGE
# ==========================================

def allowed_file(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


# ==========================================
# DATABASE CONNECTION
# ==========================================

def get_db_connection():

    conn = sqlite3.connect(DATABASE, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    return conn


# ==========================================
# INITIALIZE DATABASE
# ==========================================

def init_db():

    conn = get_db_connection()

    try:

        conn.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                price REAL NOT NULL,
                image TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS restaurant_tables (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                table_number INTEGER UNIQUE NOT NULL,
                capacity INTEGER NOT NULL,
                x INTEGER NOT NULL,
                y INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'free'
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL,
                reservation_date TEXT NOT NULL,
                reservation_time TEXT NOT NULL,
                guests INTEGER NOT NULL,
                table_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'reserved',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (table_id) REFERENCES restaurant_tables(id)
            )
        """)

        table_count = conn.execute(
            "SELECT COUNT(*) FROM restaurant_tables"
        ).fetchone()[0]

        if table_count == 0:

            tables = [
                (1, 2, 30, 15),
                (2, 2, 70, 15),
                (3, 4, 30, 32),
                (4, 4, 70, 32),
                (5, 2, 30, 50),
                (6, 2, 70, 50),
                (7, 4, 30, 68),
                (8, 4, 70, 68),
                (9, 6, 30, 85),
                (10, 6, 70, 85)
            ]

            conn.executemany("""
                INSERT INTO restaurant_tables
                    (table_number, capacity, x, y, status)
                VALUES (?, ?, ?, ?, 'free')
            """, tables)

        product_count = conn.execute(
            "SELECT COUNT(*) FROM products"
        ).fetchone()[0]

        if product_count == 0:

            products = [
                ("Bruschetta Classica", "Starters",
                 "Toasted bread with fresh tomatoes, basil and olive oil.", 650, ""),
                ("Burrata e Pomodorini", "Starters",
                 "Creamy burrata with cherry tomatoes and basil.", 950, ""),
                ("Insalata Caprese", "Starters",
                 "Fresh mozzarella, tomatoes and basil.", 800, ""),
                ("Spaghetti Carbonara", "Main Courses",
                 "Traditional Italian pasta with egg, cheese and pancetta.", 1250, ""),
                ("Tagliatelle al Tartufo", "Main Courses",
                 "Fresh tagliatelle with a delicate truffle sauce.", 1450, ""),
                ("Risotto ai Funghi", "Main Courses",
                 "Creamy risotto with seasonal mushrooms.", 1300, ""),
                ("Tiramisu", "Desserts",
                 "Classic Italian dessert with coffee and mascarpone.", 600, ""),
                ("Panna Cotta", "Desserts",
                 "Silky vanilla panna cotta with berry sauce.", 550, "")
            ]

            conn.executemany("""
                INSERT INTO products
                    (name, category, description, price, image)
                VALUES (?, ?, ?, ?, ?)
            """, products)

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


# ==========================================
# LOGIN PROTECTION
# ==========================================

def login_required(view):

    @wraps(view)
    def wrapped_view(*args, **kwargs):

        if not session.get("logged_in"):

            flash(
                "Please log in to access the admin area.",
                "warning"
            )

            return redirect(url_for("login"))

        return view(*args, **kwargs)

    return wrapped_view


# ==========================================
# RESERVATION TIME SLOTS
# ==========================================

def get_time_slots():

    slots = []

    current = datetime.strptime("12:00", "%H:%M")
    end = datetime.strptime("22:30", "%H:%M")

    while current <= end:
        slots.append(current.strftime("%H:%M"))
        current += timedelta(minutes=30)

    return slots


# ==========================================
# CHECK TABLE AVAILABILITY
# ==========================================

def has_table_conflict(
    conn, table_id, reservation_date, reservation_time
):

    requested = datetime.strptime(
        f"{reservation_date} {reservation_time}",
        "%Y-%m-%d %H:%M"
    )

    reservations = conn.execute("""
        SELECT reservation_time
        FROM reservations
        WHERE table_id = ?
          AND reservation_date = ?
          AND status IN ('reserved', 'confirmed', 'occupied')
    """, (
        table_id,
        reservation_date
    )).fetchall()

    for item in reservations:

        existing = datetime.strptime(
            f"{reservation_date} {item['reservation_time']}",
            "%Y-%m-%d %H:%M"
        )

        difference = abs(
            (requested - existing).total_seconds()
        )

        if difference < 90 * 60:
            return True

    return False


# ==========================================
# LIVE TABLE AVAILABILITY API
# ==========================================

@app.route("/api/table-availability", methods=["GET"])
def table_availability():

    reservation_date = request.args.get("date", "").strip()
    reservation_time = request.args.get("time", "").strip()

    try:

        chosen_date = datetime.strptime(
            reservation_date, "%Y-%m-%d"
        ).date()

        chosen_time = datetime.strptime(
            reservation_time, "%H:%M"
        ).time()

    except ValueError:

        return jsonify({
            "success": False,
            "message": "Invalid reservation date or time."
        }), 400

    if reservation_time not in get_time_slots():

        return jsonify({
            "success": False,
            "message": "Invalid reservation time."
        }), 400

    if datetime.combine(chosen_date, chosen_time) <= datetime.now():

        return jsonify({
            "success": False,
            "message": "Please select a future reservation time."
        }), 400

    conn = get_db_connection()

    try:

        tables = conn.execute("""
            SELECT *
            FROM restaurant_tables
            ORDER BY table_number
        """).fetchall()

        table_list = []

        for table in tables:

            status = (
                "reserved"
                if has_table_conflict(
                    conn,
                    table["id"],
                    reservation_date,
                    reservation_time
                )
                else "free"
            )

            table_list.append({
                "id": table["id"],
                "table_number": table["table_number"],
                "capacity": table["capacity"],
                "x": table["x"],
                "y": table["y"],
                "status": status
            })

        response = jsonify({
            "success": True,
            "tables": table_list
        })

        response.headers["Cache-Control"] = "no-store"

        return response

    finally:
        conn.close()


# ==========================================
# HOME PAGE
# ==========================================

@app.route("/")
def index():

    return render_template("index.html")


# ==========================================
# MENU PAGE
# ==========================================

@app.route("/menu")
def menu():

    conn = get_db_connection()

    try:

        products = conn.execute("""
            SELECT *
            FROM products
            ORDER BY category, name
        """).fetchall()

    finally:
        conn.close()

    return render_template(
        "menu.html",
        products=products
    )


# ==========================================
# RESERVATIONS PAGE
# ==========================================

@app.route("/reservations", methods=["GET", "POST"])
def reservations():

    if request.method == "POST":

        customer_name = request.form.get(
            "customer_name", ""
        ).strip()

        phone = request.form.get(
            "phone", ""
        ).strip()

        reservation_date = request.form.get(
            "reservation_date", ""
        ).strip()

        reservation_time = request.form.get(
            "reservation_time", ""
        ).strip()

        table_id_raw = request.form.get(
            "table_id", ""
        ).strip()

        guests_raw = request.form.get(
            "guests", ""
        ).strip()

        def reservation_redirect():

            if (
                len(reservation_date) == 10
                and reservation_time in get_time_slots()
            ):

                return redirect(url_for(
                    "reservations",
                    date=reservation_date,
                    time=reservation_time
                ))

            return redirect(url_for("reservations"))

        try:

            guests = int(guests_raw)
            table_id = int(table_id_raw)

            chosen_date = datetime.strptime(
                reservation_date, "%Y-%m-%d"
            ).date()

            chosen_time = datetime.strptime(
                reservation_time, "%H:%M"
            ).time()

        except (ValueError, TypeError):

            flash(
                "Please complete all reservation details correctly.",
                "danger"
            )

            return reservation_redirect()

        if (
            not customer_name
            or not phone
            or len(customer_name) > 100
            or len(phone) > 30
        ):

            flash(
                "Please enter a valid name and phone number.",
                "danger"
            )

            return reservation_redirect()

        if chosen_date < date.today():

            flash(
                "Please choose a date that is not in the past.",
                "danger"
            )

            return reservation_redirect()

        requested_datetime = datetime.combine(
            chosen_date,
            chosen_time
        )

        if requested_datetime <= datetime.now():

            flash(
                "Please choose a future reservation time.",
                "danger"
            )

            return reservation_redirect()

        if reservation_time not in get_time_slots():

            flash(
                "Please select a valid reservation time.",
                "danger"
            )

            return reservation_redirect()

        if guests < 1 or guests > 6:

            flash(
                "The number of guests must be between 1 and 6.",
                "danger"
            )

            return reservation_redirect()

        conn = get_db_connection()

        try:

            conn.execute("BEGIN IMMEDIATE")

            table = conn.execute("""
                SELECT *
                FROM restaurant_tables
                WHERE id = ?
            """, (table_id,)).fetchone()

            if not table:

                conn.rollback()

                flash(
                    "The selected table could not be found.",
                    "danger"
                )

                return reservation_redirect()

            if guests > table["capacity"]:

                conn.rollback()

                flash(
                    "This table does not have enough seats.",
                    "danger"
                )

                return reservation_redirect()

            if has_table_conflict(
                conn,
                table_id,
                reservation_date,
                reservation_time
            ):

                conn.rollback()

                flash(
                    "This table is already reserved around that time. Please choose another table.",
                    "warning"
                )

                return reservation_redirect()

            conn.execute("""
                INSERT INTO reservations (
                    customer_name,
                    phone,
                    reservation_date,
                    reservation_time,
                    guests,
                    table_id,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?, 'reserved')
            """, (
                customer_name,
                phone,
                reservation_date,
                reservation_time,
                guests,
                table_id
            ))

            conn.commit()

            flash(
                "Your table reservation has been received. Thank you!",
                "success"
            )

        except sqlite3.Error:

            conn.rollback()

            app.logger.exception(
                "Database error while saving reservation"
            )

            flash(
                "We could not save your reservation. Please try again.",
                "danger"
            )

        finally:
            conn.close()

        return reservation_redirect()

    selected_date = (
        request.args.get("date")
        or date.today().isoformat()
    )

    selected_time = (
        request.args.get("time")
        or "19:00"
    )

    try:

        datetime.strptime(selected_date, "%Y-%m-%d")

        if selected_time not in get_time_slots():
            raise ValueError("Invalid reservation time")

    except ValueError:

        selected_date = date.today().isoformat()
        selected_time = "19:00"

    conn = get_db_connection()

    try:

        tables = conn.execute("""
            SELECT *
            FROM restaurant_tables
            ORDER BY table_number
        """).fetchall()

        table_list = []

        for table in tables:

            table_data = dict(table)

            if has_table_conflict(
                conn,
                table["id"],
                selected_date,
                selected_time
            ):

                table_data["status"] = "reserved"

            else:

                table_data["status"] = "free"

            table_list.append(table_data)

    finally:
        conn.close()

    return render_template(
        "reservations.html",
        tables=table_list,
        time_slots=get_time_slots(),
        selected_date=selected_date,
        selected_time=selected_time
    )


# ==========================================
# ADMIN LOGIN
# ==========================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        username = request.form.get(
            "username", ""
        ).strip()

        password = request.form.get(
            "password", ""
        )

        password_is_valid = False

        if ADMIN_PASSWORD_HASH:

            try:
                password_is_valid = check_password_hash(
                    ADMIN_PASSWORD_HASH,
                    password
                )
            except (ValueError, TypeError):
                app.logger.exception("Invalid admin password hash.")

        if (
            username == ADMIN_USERNAME
            and password_is_valid
        ):

            session.clear()
            session["logged_in"] = True

            flash(
                "Welcome to the admin dashboard.",
                "success"
            )

            return redirect(url_for("admin"))

        flash(
            "Incorrect username or password.",
            "danger"
        )

    return render_template("login.html")


# ==========================================
# ADMIN DASHBOARD
# ==========================================

@app.route("/admin", methods=["GET", "POST"])
@login_required
def admin():

    if request.method == "POST":

        name = request.form.get("name", "").strip()
        category = request.form.get("category", "").strip()
        description = request.form.get("description", "").strip()

        image_name = ""

        try:
            price = float(request.form.get("price", "0"))
        except (ValueError, TypeError):
            price = 0

        image = request.files.get("image")

        if not name or not category or not description or price <= 0:

            flash(
                "Please complete all product fields with a valid price.",
                "danger"
            )

            return redirect(url_for("admin"))

        if category not in ALLOWED_CATEGORIES:

            flash(
                "Please select a valid product category.",
                "danger"
            )

            return redirect(url_for("admin"))

        if image and image.filename:

            if not allowed_file(image.filename):

                flash(
                    "Please upload a PNG, JPG, JPEG or WEBP image.",
                    "danger"
                )

                return redirect(url_for("admin"))

            safe_name = secure_filename(image.filename)

            if "." not in safe_name:

                flash(
                    "Invalid image filename.",
                    "danger"
                )

                return redirect(url_for("admin"))

            extension = safe_name.rsplit(".", 1)[1].lower()

            image_name = f"{uuid.uuid4().hex}.{extension}"

            image.save(
                os.path.join(
                    app.config["UPLOAD_FOLDER"],
                    image_name
                )
            )

        conn = get_db_connection()

        try:

            conn.execute("""
                INSERT INTO products (
                    name, category, description, price, image
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                name,
                category,
                description,
                price,
                image_name
            ))

            conn.commit()

        except sqlite3.Error:

            conn.rollback()

            if image_name:
                try:
                    os.remove(
                        os.path.join(
                            app.config["UPLOAD_FOLDER"],
                            image_name
                        )
                    )
                except OSError:
                    pass

            app.logger.exception("Could not add product.")

            flash(
                "Could not add the product. Please try again.",
                "danger"
            )

            return redirect(url_for("admin"))

        finally:
            conn.close()

        flash(
            "Product added successfully.",
            "success"
        )

        return redirect(url_for("admin"))

    conn = get_db_connection()

    today = date.today().isoformat()
    current_month = date.today().strftime("%Y-%m")

    try:

        # PRODUCTS

        products = conn.execute("""
            SELECT *
            FROM products
            ORDER BY id DESC
        """).fetchall()

        total_products = len(products)

        # UPCOMING RESERVATIONS

        active_reservations = conn.execute("""
            SELECT
                reservations.*,
                restaurant_tables.table_number,
                restaurant_tables.capacity
            FROM reservations
            JOIN restaurant_tables
                ON reservations.table_id = restaurant_tables.id
            WHERE reservations.reservation_date >= ?
              AND reservations.status != 'cancelled'
            ORDER BY reservation_date ASC, reservation_time ASC
        """, (today,)).fetchall()

        # RESERVATION HISTORY

        history_reservations = conn.execute("""
            SELECT
                reservations.*,
                restaurant_tables.table_number,
                restaurant_tables.capacity
            FROM reservations
            JOIN restaurant_tables
                ON reservations.table_id = restaurant_tables.id
            WHERE reservations.reservation_date < ?
               OR reservations.status = 'cancelled'
            ORDER BY reservation_date DESC, reservation_time DESC
        """, (today,)).fetchall()

        # TOTAL STATISTICS

        total_reservations = conn.execute("""
            SELECT COUNT(*)
            FROM reservations
        """).fetchone()[0]

        pending_reservations = conn.execute("""
            SELECT COUNT(*)
            FROM reservations
            WHERE status = 'reserved'
              AND reservation_date >= ?
        """, (today,)).fetchone()[0]

        confirmed_reservations = conn.execute("""
            SELECT COUNT(*)
            FROM reservations
            WHERE status = 'confirmed'
              AND reservation_date >= ?
        """, (today,)).fetchone()[0]

        monthly_reservations = conn.execute("""
            SELECT COUNT(*)
            FROM reservations
            WHERE substr(reservation_date, 1, 7) = ?
        """, (current_month,)).fetchone()[0]

        # CUSTOMER MANAGEMENT

        customers = conn.execute("""
            SELECT
                MIN(customer_name) AS customer_name,
                phone,
                COUNT(*) AS total_visits,
                MAX(reservation_date) AS last_reservation
            FROM reservations
            WHERE status != 'cancelled'
            GROUP BY phone
            ORDER BY total_visits DESC, last_reservation DESC
        """).fetchall()

        print("CUSTOMERS FOUND:", len(customers))
        print("CUSTOMERS DATA:", [dict(c) for c in customers])

        # VIP CUSTOMERS

        vip_customers = [
            customer for customer in customers
            if customer["total_visits"] >= 3
        ]

        total_customers = len(customers)
        total_vip_customers = len(vip_customers)

        # NEW CUSTOMERS THIS MONTH

        new_customers_this_month = conn.execute("""
            SELECT COUNT(*)
            FROM (
                SELECT phone
                FROM reservations
                WHERE status != 'cancelled'
                GROUP BY phone
                HAVING MIN(substr(reservation_date, 1, 7)) = ?
            )
        """, (current_month,)).fetchone()[0]

        # MONTHLY ANALYTICS - LAST 6 MONTHS

        monthly_analytics = conn.execute("""
            SELECT
                substr(reservation_date, 1, 7) AS month,
                COUNT(*) AS total
            FROM reservations
            WHERE status != 'cancelled'
              AND reservation_date >= date('now', 'start of month', '-5 months')
            GROUP BY substr(reservation_date, 1, 7)
            ORDER BY month ASC
        """).fetchall()

    finally:
        conn.close()

    return render_template(
        "admin.html",
        products=products,

        reservations=active_reservations,
        active_reservations=active_reservations,
        history_reservations=history_reservations,

        total_products=total_products,
        total_reservations=total_reservations,
        pending_reservations=pending_reservations,
        confirmed_reservations=confirmed_reservations,

        customers=customers,
        vip_customers=vip_customers,
        total_customers=total_customers,
        total_vip_customers=total_vip_customers,

        monthly_reservations=monthly_reservations,
        new_customers_this_month=new_customers_this_month,
        monthly_analytics=monthly_analytics
    )


# ==========================================
# DELETE RESERVATION FROM HISTORY
# ==========================================

@app.route(
    "/admin/reservation/<int:reservation_id>/delete",
    methods=["POST"]
)
@login_required
def delete_reservation(reservation_id):

    conn = get_db_connection()

    try:

        reservation = conn.execute("""
            SELECT id, reservation_date, status
            FROM reservations
            WHERE id = ?
        """, (reservation_id,)).fetchone()

        if not reservation:

            flash("Reservation not found.", "warning")

        elif (
            reservation["reservation_date"] >= date.today().isoformat()
            and reservation["status"] != "cancelled"
        ):

            flash(
                "Only past or cancelled reservations can be deleted.",
                "warning"
            )

        else:

            conn.execute("""
                DELETE FROM reservations
                WHERE id = ?
            """, (reservation_id,))

            conn.commit()

            flash(
                "Reservation deleted from history.",
                "success"
            )

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("Could not delete reservation.")

        flash(
            "Could not delete the reservation.",
            "danger"
        )

    finally:
        conn.close()

    return redirect(url_for("admin"))


# ==========================================
# CONFIRM RESERVATION
# ==========================================

@app.route(
    "/admin/reservation/<int:reservation_id>/confirm",
    methods=["POST"]
)
@login_required
def confirm_reservation(reservation_id):

    conn = get_db_connection()

    try:

        reservation = conn.execute("""
            SELECT id, status
            FROM reservations
            WHERE id = ?
        """, (reservation_id,)).fetchone()

        if not reservation:

            flash("Reservation not found.", "warning")

        elif reservation["status"] == "cancelled":

            flash(
                "A cancelled reservation cannot be confirmed.",
                "warning"
            )

        elif reservation["status"] == "confirmed":

            flash(
                "This reservation is already confirmed.",
                "info"
            )

        else:

            conn.execute("""
                UPDATE reservations
                SET status = 'confirmed'
                WHERE id = ?
            """, (reservation_id,))

            conn.commit()

            flash(
                "Reservation confirmed successfully.",
                "success"
            )

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("Could not confirm reservation.")

        flash(
            "Could not confirm the reservation.",
            "danger"
        )

    finally:
        conn.close()

    return redirect(url_for("admin"))


# ==========================================
# CANCEL RESERVATION
# ==========================================

@app.route(
    "/admin/reservation/<int:reservation_id>/cancel",
    methods=["POST"]
)
@login_required
def cancel_reservation(reservation_id):

    conn = get_db_connection()

    try:

        reservation = conn.execute("""
            SELECT id, status
            FROM reservations
            WHERE id = ?
        """, (reservation_id,)).fetchone()

        if not reservation:

            flash("Reservation not found.", "warning")

        elif reservation["status"] == "cancelled":

            flash(
                "This reservation is already cancelled.",
                "warning"
            )

        else:

            conn.execute("""
                UPDATE reservations
                SET status = 'cancelled'
                WHERE id = ?
            """, (reservation_id,))

            conn.commit()

            flash(
                "Reservation cancelled successfully.",
                "success"
            )

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("Could not cancel reservation.")

        flash(
            "Could not cancel the reservation.",
            "danger"
        )

    finally:
        conn.close()

    return redirect(url_for("admin"))


# ==========================================
# DELETE PRODUCT
# ==========================================

@app.route(
    "/delete/<int:product_id>",
    methods=["POST", "GET"]
)
@login_required
def delete_product(product_id):

    conn = get_db_connection()

    try:

        product = conn.execute(
            "SELECT image FROM products WHERE id = ?",
            (product_id,)
        ).fetchone()

        if product:

            conn.execute(
                "DELETE FROM products WHERE id = ?",
                (product_id,)
            )

            conn.commit()

            if product["image"]:

                image_path = os.path.join(
                    app.config["UPLOAD_FOLDER"],
                    product["image"]
                )

                if os.path.isfile(image_path):

                    try:
                        os.remove(image_path)
                    except OSError:
                        app.logger.warning(
                            "Could not remove product image: %s",
                            image_path
                        )

            flash("Product deleted.", "success")

        else:

            flash("Product not found.", "warning")

    except sqlite3.Error:

        conn.rollback()
        app.logger.exception("Could not delete product.")

        flash(
            "Could not delete the product.",
            "danger"
        )

    finally:
        conn.close()

    return redirect(url_for("admin"))


# ==========================================
# LOGOUT
# ==========================================

@app.route("/logout")
def logout():

    session.clear()

    flash(
        "You have been logged out.",
        "success"
    )

    return redirect(url_for("login"))


# ==========================================
# RUN APPLICATION
# ==========================================

if __name__ == "__main__":

    init_db()

    app.run(debug=True)
