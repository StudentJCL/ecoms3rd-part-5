from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
import mysql.connector
import re
from werkzeug.utils import secure_filename
import uuid
import os
from PIL import Image  # pillow (pip install pillow)

app = Flask(__name__)
app.secret_key = "supersecretkey"

def get_db_connection():
    return mysql.connector.connect(
        host="localhost",      # change if your MySQL is hosted elsewhere
        user="root",           # your MySQL username
        password="",           # your MySQL password
        database="ecoms3rddb"      # your database name
    )


UPLOAD_FOLDER = os.path.join("static", "images")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "jfif"}

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def save_image(file):
    if file and allowed_file(file.filename):
        ext = file.filename.rsplit(".", 1)[1].lower()
        unique_name = f"{uuid.uuid4().hex}.jpg"  # we’ll standardize to .jpg
        filepath = os.path.join(UPLOAD_FOLDER, unique_name)

        # make sure upload folder exists
        os.makedirs(UPLOAD_FOLDER, exist_ok=True)

        if ext == "jfif":
            # Convert jfif → jpg
            img = Image.open(file.stream).convert("RGB")
            img.save(filepath, "JPEG")
        else:
            # Save other formats directly, but convert to jpg for consistency
            img = Image.open(file.stream).convert("RGB")
            img.save(filepath, "JPEG")

        return f"/static/images/{unique_name}"

    return None


@app.route("/")
def index():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    user_id = session.get("user_id")
    selected_category = request.args.get("category")

    # Featured products (unchanged)
    cursor.execute("""
        SELECT p.*, u.username AS seller_name
        FROM products p
        JOIN users u ON p.user_id = u.id
        WHERE p.is_deleted = 0 AND p.is_featured = 1
        ORDER BY p.total_purchases DESC
    """)
    featured_products = cursor.fetchall()

    # Add variants & fallback image for featured
    for product in featured_products:
        cursor.execute("SELECT * FROM product_variants WHERE product_id=%s", (product["id"],))
        variants = cursor.fetchall()
        product["variants"] = variants

        if not product.get("image_url"):
            for v in variants:
                if v.get("image_url"):
                    product["image_url"] = v["image_url"]
                    break

    # Fetch normal products with priority for liked
    if selected_category:
        category_filter = "AND p.category = %s"
        params = [selected_category]
    else:
        category_filter = ""
        params = []

    cursor.execute(f"""
        SELECT p.*, u.username AS seller_name,
               CASE WHEN pl.user_id IS NOT NULL THEN 1 ELSE 0 END AS is_liked
        FROM products p
        JOIN users u ON p.user_id = u.id
        LEFT JOIN product_likes pl ON pl.product_id = p.id AND pl.user_id = %s
        WHERE p.is_deleted = 0 {category_filter}
        ORDER BY is_liked DESC, p.created_at DESC
    """, [user_id or 0] + params)

    products = cursor.fetchall()

    # Add variants & fallback image
    for product in products:
        cursor.execute("SELECT * FROM product_variants WHERE product_id=%s", (product["id"],))
        variants = cursor.fetchall()
        product["variants"] = variants

        if not product.get("image_url"):
            for v in variants:
                if v.get("image_url"):
                    product["image_url"] = v["image_url"]
                    break

    # Notification logic (unchanged)
    has_activity = False
    if user_id:
        if session.get("is_seller"):
            cursor.execute("""
                SELECT COUNT(*) AS cnt
                FROM orders o
                JOIN products p ON o.product_id = p.id
                WHERE p.user_id = %s
                  AND o.status IN ('pending', 'approved')
                  AND o.seller_notified = 0
            """, (user_id,))
            has_activity = cursor.fetchone()["cnt"] > 0
        else:
            cursor.execute("""
                SELECT COUNT(*) AS cnt
                FROM orders
                WHERE buyer_id = %s
                  AND status IN ('pending', 'approved')
                  AND buyer_notified = 0
            """, (user_id,))
            has_activity = cursor.fetchone()["cnt"] > 0

    conn.close()

    return render_template(
        "index.html",
        products=products,
        featured_products=featured_products,
        has_activity=has_activity,
        selected_category=selected_category
    )

# Store links in a simple table: reference_links (id, link)
@app.route("/reference_links", methods=["GET", "POST"])
def reference_links():
    if request.method == "POST":
        link = request.form.get("link")
        if link:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute("INSERT INTO reference_links (link) VALUES (%s)", (link,))
            conn.commit()
            conn.close()
            flash("Link added successfully!", "success")
        return redirect(url_for("reference_links"))

    # Fetch all links
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM reference_links ORDER BY id DESC")
    links = cursor.fetchall()
    conn.close()

    return render_template("reference_links.html", links=links)

@app.route("/toggle_like/<int:product_id>", methods=["POST"])
def toggle_like(product_id):
    if "user_id" not in session:
        return jsonify({"success": False, "message": "Login required"}), 401

    user_id = session["user_id"]
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT id FROM product_likes WHERE user_id=%s AND product_id=%s",
                   (user_id, product_id))
    like = cursor.fetchone()

    if like:
        cursor.execute("DELETE FROM product_likes WHERE id=%s", (like["id"],))
        liked = False
        message = "Product removed from your liked list."
    else:
        cursor.execute("INSERT INTO product_likes (user_id, product_id) VALUES (%s,%s)",
                       (user_id, product_id))
        liked = True
        message = "Product added to your liked list."

    conn.commit()
    conn.close()

    return jsonify({"success": True, "liked": liked, "message": message})


@app.route("/admin/toggle_featured/<int:product_id>", methods=["POST"])
def toggle_featured(product_id):
    data = request.get_json()
    is_featured = 1 if data.get("is_featured") else 0

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE products SET is_featured=%s WHERE id=%s", (is_featured, product_id))
    conn.commit()
    conn.close()

    return {"message": "Product featured status updated."}

@app.route("/notify_seller_order/<int:order_id>", methods=["POST"])
def notify_seller_order(order_id):
    if "user_id" not in session or not session.get("is_seller"):
        flash("Unauthorized access.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Update seller_notified safely
    cursor.execute("""
        UPDATE orders o
        JOIN products p ON o.product_id = p.id
        SET o.seller_notified = 1
        WHERE o.id = %s AND p.user_id = %s
    """, (order_id, session["user_id"]))
    
    conn.commit()
    conn.close()

    flash("You have acknowledged the order update.", "success")
    # Redirect to homepage so the notification disappears
    return redirect(url_for("index"))


@app.route("/admin/orders")
def admin_orders():
    if "user_id" not in session or session.get("role") != "admin":
        flash("Access denied. Admins only.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
    SELECT o.id, o.quantity, o.status, o.payment_method,
           p.name AS product_name, p.price,
           u.username AS buyer_name, v.color
    FROM orders o
    JOIN products p ON o.product_id = p.id
    JOIN users u ON o.buyer_id = u.id
    JOIN product_variants v ON o.variant_id = v.id
    WHERE o.status IN ('pending', 'approved')  -- exclude canceled orders
    ORDER BY o.id DESC
    """)
    orders = cursor.fetchall()
    conn.close()

    # Filter out any canceled orders
    orders = [o for o in orders if o['status'].lower() != 'cancelled']

    return render_template("admin_order.html", orders=orders)

@app.route("/seller/reported_orders")
def seller_reported_orders():
    if "user_id" not in session or not session.get("is_seller"):
        flash("Access denied", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
        SELECT o.id AS order_id, o.quantity, o.status, p.name AS product_name, p.image_url, u.username AS buyer_name,
               r.reason AS report_reason, r.report_id
        FROM orders o
        JOIN products p ON o.product_id = p.id
        JOIN users u ON o.buyer_id = u.id
        JOIN reports r ON o.id = r.order_id
        WHERE o.seller_id=%s AND o.report_status='reported'
        ORDER BY r.created_at DESC
    """, (session["user_id"],))

    reported_orders = cursor.fetchall()
    conn.close()
    return render_template("seller_reported_orders.html", reported_orders=reported_orders)

@app.route("/seller/redeliver/<int:order_id>")
def seller_redeliver_order(order_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE orders 
        SET report_status='redelivering', status='out-for-delivery'
        WHERE id=%s
    """, (order_id,))
    conn.commit()
    conn.close()
    flash("Order marked for redelivery!", "success")
    return redirect(url_for("seller_reported_orders"))

@app.route("/seller/report_chat/<int:report_id>")
def view_report_chat(report_id):
    if "user_id" not in session or not session.get("is_seller"):
        flash("Access denied", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("""
        SELECT r.report_id, r.reason, r.created_at, u.username AS buyer_name, o.product_id, p.name AS product_name
        FROM reports r
        JOIN orders o ON r.order_id = o.id
        JOIN users u ON r.buyer_id = u.id
        JOIN products p ON o.product_id = p.id
        WHERE r.report_id=%s
    """, (report_id,))
    report = cursor.fetchone()
    conn.close()

    if not report:
        flash("Report not found.", "error")
        return redirect(url_for("seller_reported_orders"))

    return render_template("seller_report_chat.html", report=report)


@app.route("/admin/approve_order/<int:order_id>")
def admin_approve_order(order_id):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Mark order as approved
    cursor.execute("UPDATE orders SET status='approved' WHERE id=%s", (order_id,))
    conn.commit()

    # Fetch order details
    cursor.execute("""
        SELECT o.buyer_id, o.product_id, p.user_id AS seller_id, o.quantity
        FROM orders o
        JOIN products p ON o.product_id = p.id
        WHERE o.id=%s
    """, (order_id,))
    result = cursor.fetchone()

    if result:
        buyer_id = result["buyer_id"]
        seller_id = result["seller_id"]
        product_id = result["product_id"]
        quantity = result["quantity"]

        # Mark notifications
        cursor.execute("UPDATE orders SET buyer_notified=1, seller_notified=1 WHERE id=%s", (order_id,))
        conn.commit()

        # OPTIONAL STEP:
        # You can keep a purchase counter inside the product table
        cursor.execute("""
            UPDATE products 
            SET total_purchases = COALESCE(total_purchases, 0) + %s
            WHERE id=%s
        """, (quantity, product_id))
        conn.commit()

    conn.close()
    flash("Order approved. Buyer and Seller have been notified.", "success")
    return redirect(url_for("admin_orders"))


@app.route("/admin/decline_order/<int:order_id>")
def admin_decline_order(order_id):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Step 1: Fetch variant_id and quantity before updating status
    cursor.execute("""
        SELECT variant_id, quantity, buyer_id 
        FROM orders 
        WHERE id=%s AND status IN ('pending', 'approved')
    """, (order_id,))
    order = cursor.fetchone()

    if not order:
        conn.close()
        flash("Order cannot be declined or already processed.", "error")
        return redirect(url_for("admin_orders"))

    variant_id = order["variant_id"]
    quantity = order["quantity"]
    buyer_id = order["buyer_id"]

    # Step 2: Restore stock
    cursor.execute("""
        UPDATE product_variants 
        SET stock = stock + %s 
        WHERE id = %s
    """, (quantity, variant_id))

    # Step 3: Update order status and notify buyer
    cursor.execute("""
        UPDATE orders 
        SET status='declined', buyer_notified=1 
        WHERE id=%s
    """, (order_id,))

    conn.commit()
    conn.close()

    flash("Order declined. Buyer has been notified. Stock has been restored.", "error")
    return redirect(url_for("admin_orders"))

@app.route("/seller/deliver_to_rider/<int:order_id>")
def seller_deliver_to_rider(order_id):
    # Ensure the user is logged in and is a seller
    if "user_id" not in session or not session.get("is_seller"):
        flash("You must be logged in as a seller to deliver orders.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Change the order to shipped for buyer, ready for delivery for riders
    cursor.execute("""
        UPDATE orders
        SET status = 'shipped',
            delivery_status = 'ready_for_delivery'
        WHERE id = %s
          AND status = 'approved'
    """, (order_id,))

    if cursor.rowcount > 0:
        flash("✅ Success Deliver! Order is now shipped and available for riders.", "success")
    else:
        flash("⚠️ Order cannot be delivered. Make sure it’s approved.", "warning")

    conn.commit()
    conn.close()

    return redirect(url_for("seller_orders"))

@app.route("/seller/redeliver_to_rider/<int:order_id>")
def seller_redeliver_to_rider(order_id):
    if "user_id" not in session or not session.get("is_seller"):
        flash("You must be a seller to redeliver orders.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # ✅ Reset delivery status and clear the rider assignment
    cursor.execute("""
        UPDATE orders
        SET delivery_status = 'ready_for_delivery',
            rider_id = NULL,
            status = 'shipped'       -- notify buyer as shipped again
        WHERE id = %s
          AND delivery_status = 'returned_to_seller'
    """, (order_id,))

    if cursor.rowcount == 0:
        flash("Order cannot be redelivered. Please check its status.", "warning")
    else:
        flash("Order has been sent back to the rider queue for redelivery.", "success")

    conn.commit()
    conn.close()

    return redirect(url_for("seller_orders"))


@app.route("/rider/accept/<int:order_id>")
def rider_accept(order_id):
    if "role" not in session or session["role"] != "rider":
        flash("Unauthorized access.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Assign rider if order is still available
    cursor.execute("""
        UPDATE orders
        SET rider_id = %s, delivery_status = 'out_for_delivery'
        WHERE id = %s AND delivery_status = 'ready_for_delivery'
    """, (session["user_id"], order_id))

    if cursor.rowcount == 0:
        flash("This order has already been taken by another rider.", "warning")
    else:
        flash("You have accepted the delivery!", "success")

    conn.commit()
    conn.close()

    return redirect(url_for("rider_dashboard"))


# This route could be triggered when seller marks an order as delivered
@app.route("/order/deliver/<int:order_id>")
def deliver_order(order_id):
    conn = get_db_connection()
    cursor = conn.cursor()

    # Fetch order
    cursor.execute("SELECT variant_id, quantity FROM orders WHERE id=%s", (order_id,))
    order = cursor.fetchone()
    if not order:
        flash("Order not found.", "error")
        conn.close()
        return redirect(url_for("seller_dashboard"))

    variant_id, quantity = order

    # Reduce stock
    cursor.execute("UPDATE product_variants SET stock = stock - %s WHERE id=%s", (quantity, variant_id))

    # Update order status
    cursor.execute("UPDATE orders SET status='delivered' WHERE id=%s", (order_id,))
    conn.commit()
    conn.close()
    flash("Order delivered and stock updated.", "success")
    return redirect(url_for("seller_dashboard"))



@app.route("/seller/orders")
def seller_orders():
    if "user_id" not in session or not session.get("is_seller"):
        flash("Please login as a seller to view your orders.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Fetch orders including returned_to_seller
    cursor.execute("""
        SELECT 
            o.id AS order_id,
            u.username AS buyer_name,
            p.name AS product_name,
            o.image_url,
            v.color,
            o.quantity,
            o.seller_notified,
            o.status,
            o.delivery_status,             -- 👈 include delivery_status to detect returned
            p.price
        FROM orders o
        JOIN products p ON o.product_id = p.id
        JOIN product_variants v ON o.variant_id = v.id
        JOIN users u ON o.buyer_id = u.id
        WHERE p.user_id = %s
          AND (
                o.status IN ('pending', 'approved')
                OR o.delivery_status = 'returned_to_seller'   -- 👈 show returned products
              )
        ORDER BY o.id DESC
    """, (session["user_id"],))

    orders = cursor.fetchall()
    conn.close()

    return render_template("seller_order.html", orders=orders)


@app.route("/add_to_cart/<int:product_id>/<int:variant_id>", methods=["POST"])
def add_to_cart(product_id, variant_id):
    if "user_id" not in session:
        return "login_required", 401

    quantity = int(request.form.get("quantity", 1))
    conn = get_db_connection()
    cursor = conn.cursor()

    # Check stock
    cursor.execute("SELECT stock FROM product_variants WHERE id=%s", (variant_id,))
    variant = cursor.fetchone()
    if not variant or variant[0] < quantity:
        conn.close()
        return "not_enough_stock", 409

    # Check if already in cart
    cursor.execute("""
        SELECT quantity FROM cart 
        WHERE user_id=%s AND product_id=%s AND variant_id=%s
    """, (session["user_id"], product_id, variant_id))
    existing = cursor.fetchone()

    if existing:
        conn.close()
        return "already_in_cart", 409

    # Insert new cart item
    cursor.execute("""
        INSERT INTO cart (user_id, product_id, variant_id, quantity)
        VALUES (%s, %s, %s, %s)
    """, (session["user_id"], product_id, variant_id, quantity))

    conn.commit()
    conn.close()
    return "added", 200

@app.route("/checkout", methods=["POST"])
def checkout():
    if "user_id" not in session:
        flash("Please login to checkout.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # ✅ Always fetch latest user info
    cursor.execute("SELECT email, address, phone FROM users WHERE id=%s", (session["user_id"],))
    user_info = cursor.fetchone()

    # ✅ Require user info
    if not user_info or not user_info["email"] or not user_info["address"] or not user_info["phone"]:
        flash("Please complete your profile (email, address, phone) before checkout.", "error")
        conn.close()
        return redirect(url_for("profile"))

    # --- Existing logic for cart / product checkout ---
    product_id = request.form.get("product_id")
    variant_id = request.form.get("variant_id")
    quantity = request.form.get("quantity", type=int, default=1)
    cart_ids = request.form.getlist("cart_ids")
    quantities = request.form.getlist("quantities")

    items = []
    if product_id and variant_id:
        cursor.execute("""
            SELECT p.id AS product_id, p.name AS product_name, p.price,
                   v.id AS variant_id, v.color, v.stock, v.image_url
            FROM products p
            JOIN product_variants v ON v.product_id = p.id
            WHERE p.id=%s AND v.id=%s
        """, (product_id, variant_id))
        row = cursor.fetchone()
        if row:
            row['quantity'] = quantity
            items.append(row)

    elif cart_ids:
        qty_dict = {int(cid): int(qty) for cid, qty in zip(cart_ids, quantities)}
        format_strings = ','.join(['%s'] * len(cart_ids))
        cursor.execute(f"""
            SELECT c.id AS cart_id, c.quantity, p.id AS product_id, p.name AS product_name, p.price,
                   v.id AS variant_id, v.color, v.stock, v.image_url
            FROM cart c
            JOIN products p ON c.product_id = p.id
            JOIN product_variants v ON c.variant_id = v.id
            WHERE c.user_id=%s AND c.id IN ({format_strings})
        """, [session["user_id"]] + cart_ids)
        rows = cursor.fetchall()
        for item in rows:
            if item['cart_id'] in qty_dict:
                item['quantity'] = qty_dict[item['cart_id']]
            items.append(item)

    conn.close()

    if not items:
        flash("No items found for checkout.", "error")
        return redirect(url_for("cart"))

    return render_template("checkout.html", items=items, user_info=user_info)


@app.route("/checkout_now")
def checkout_now():
    if "user_id" not in session:
        flash("Please login to checkout.", "error")
        return redirect(url_for("login"))

    order_item = session.get("order_now")
    if not order_item:
        flash("No item to checkout.", "error")
        return redirect(url_for("index"))

    items = [order_item]  # reuse your template logic
    return render_template("checkout.html", items=items)

@app.route("/cancel_order/<int:order_id>", methods=["POST"])
def cancel_order(order_id):
    if "user_id" not in session:
        flash("Please login to cancel orders.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Fetch variant_id and quantity before cancelling
    cursor.execute("""
        SELECT variant_id, quantity 
        FROM orders 
        WHERE id=%s AND buyer_id=%s AND status IN ('pending', 'approved')
    """, (order_id, session["user_id"]))
    order = cursor.fetchone()

    if not order:
        conn.close()
        flash("Order cannot be cancelled.", "error")
        return redirect(url_for("my_orders"))

    variant_id, quantity = order

    # Update order status to 'cancelled'
    cursor.execute("""
        UPDATE orders 
        SET status='cancelled' 
        WHERE id=%s
    """, (order_id,))

    # Restore stock
    cursor.execute("""
        UPDATE product_variants 
        SET stock = stock + %s 
        WHERE id=%s
    """, (quantity, variant_id))

    conn.commit()
    conn.close()

    flash("Order cancelled successfully. Stock has been restored.", "success")
    return redirect(url_for("my_orders"))

import os

@app.route("/my_orders")
def my_orders():
    if "user_id" not in session:
        flash("Please login to view your orders.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Include ready_for_delivery, out_for_delivery, returned_to_seller
    cursor.execute("""
        SELECT 
            o.id, 
            p.name AS product_name, 
            p.price, 
            v.color, 
            o.image_url,
            o.quantity, 
            o.payment_method, 
            o.status, 
            o.buyer_notified,
            o.delivery_status
        FROM orders o
        JOIN products p ON o.product_id = p.id
        JOIN product_variants v ON o.variant_id = v.id
        WHERE o.buyer_id = %s 
          AND (
                o.status IN ('pending', 'approved', 'shipped', 'ready_to_delivery')
                OR o.delivery_status IN ('returned_to_seller', 'ready_for_delivery', 'out_for_delivery')
              )
        ORDER BY o.id DESC
    """, (session["user_id"],))

    orders = cursor.fetchall()
    conn.close()

    return render_template("my_orders.html", orders=orders)

@app.route("/my_orders/delivered")
def my_orders_delivered():
    if "user_id" not in session:
        flash("Please login to view your delivered orders.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
        SELECT 
            o.id,
            p.id AS product_id,
            p.name AS product_name,
            v.color,
            o.image_url,
            o.quantity,
            o.delivery_status,
            r.id AS review_id,
            r.rating,
            r.comment
        FROM orders o
        JOIN products p ON o.product_id = p.id
        JOIN product_variants v ON o.variant_id = v.id
        LEFT JOIN reviews r ON r.order_id = o.id AND r.buyer_id = %s
        WHERE o.buyer_id = %s
          AND o.delivery_status = 'delivered'
        ORDER BY o.id DESC
    """, (session["user_id"], session["user_id"]))

    delivered_orders = cursor.fetchall()

    # Add a flag for template rendering
    for order in delivered_orders:
        order['reviewed'] = order['review_id'] is not None

    conn.close()

    return render_template("my_orders_delivered.html", orders=delivered_orders)

@app.route("/submit_review/<int:order_id>", methods=["POST"])
def submit_review(order_id):
    if "user_id" not in session:
        flash("Please login to submit a review.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # ✅ Make sure the order exists and belongs to this user
    cursor.execute("""
        SELECT product_id 
        FROM orders 
        WHERE id = %s AND buyer_id = %s
    """, (order_id, session["user_id"]))
    order = cursor.fetchone()

    if not order:
        flash("Invalid order or you cannot review this order.", "error")
        conn.close()
        return redirect(url_for("my_orders_delivered"))

    product_id = order[0]
    rating = int(request.form.get("rating"))
    comment = request.form.get("comment")

    # ✅ Insert review (order_id is included now)
    cursor.execute("""
        INSERT INTO reviews (order_id, product_id, buyer_id, rating, comment)
        VALUES (%s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE
            rating = VALUES(rating),
            comment = VALUES(comment)
    """, (order_id, product_id, session["user_id"], rating, comment))

    conn.commit()
    conn.close()

    flash("Thank you for your review!", "success")
    return redirect(url_for("my_orders_delivered"))



@app.route("/notify_order/<int:order_id>", methods=["POST"])
def notify_order(order_id):
    if "user_id" not in session:
        flash("Please login first.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Mark this order as notified
    cursor.execute("UPDATE orders SET buyer_notified = 1 WHERE id = %s AND buyer_id = %s",
                   (order_id, session["user_id"]))
    conn.commit()
    conn.close()

    flash("You have acknowledged the order update.", "success")
    return redirect(url_for("index"))



@app.route("/complete_payment", methods=["POST"])
def complete_payment():
    if "user_id" not in session:
        flash("Please login to complete payment.", "error")
        return redirect(url_for("login"))

    cart_ids = request.form.getlist("cart_ids")
    quantities = request.form.getlist("quantities")
    payment_method = request.form.get("payment_method")

    if not cart_ids or not payment_method:
        flash("Incomplete checkout data.", "error")
        return redirect(url_for("cart"))

    try:
        qty_dict = {int(cid): int(qty) for cid, qty in zip(cart_ids, quantities)}
    except ValueError:
        flash("Invalid quantity value.", "error")
        return redirect(url_for("cart"))

    conn = get_db_connection()
    cursor = conn.cursor()

    for cart_id in cart_ids:
        qty = qty_dict.get(int(cart_id), 1)

        cursor.execute("SELECT product_id, variant_id FROM cart WHERE id=%s AND user_id=%s",
                       (cart_id, session["user_id"]))
        row = cursor.fetchone()
        if not row:
            continue

        product_id, variant_id = row

        # Fetch only filename of image
        cursor.execute("SELECT image_url, stock FROM product_variants WHERE id=%s", (variant_id,))
        variant_row = cursor.fetchone()
        if not variant_row:
            continue

        # Extract just the filename (in case path stored)
        image_full = variant_row[0] or None
        image_filename = image_full.split('/')[-1] if image_full else None
        current_stock = variant_row[1]

        if current_stock < qty:
            flash(f"Not enough stock for product variant {variant_id}. Available: {current_stock}", "error")
            continue

        # Insert order with only filename
        cursor.execute("""
            INSERT INTO orders (buyer_id, product_id, variant_id, image_url, quantity, payment_method, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (session["user_id"], product_id, variant_id, image_filename, qty, payment_method, "pending"))

        # Reduce stock
        cursor.execute("UPDATE product_variants SET stock = stock - %s WHERE id=%s", (qty, variant_id))

        # Remove from cart
        cursor.execute("DELETE FROM cart WHERE id=%s AND user_id=%s", (cart_id, session["user_id"]))

    conn.commit()
    conn.close()

    flash("Payment submitted! Stock has been updated.", "success")
    return redirect(url_for("my_orders"))

@app.route("/admin/purchases")
def admin_purchases():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
        SELECT 
            p.id,
            p.name,
            u.username AS seller_name,
            p.total_purchases,
            COUNT(DISTINCT o.buyer_id) AS unique_buyers,
            p.is_featured
        FROM products p
        JOIN users u ON p.user_id = u.id
        JOIN orders o ON p.id = o.product_id
        WHERE o.status = 'approved' AND p.is_deleted = 0
        GROUP BY p.id, p.name, u.username, p.total_purchases, p.is_featured
        ORDER BY p.total_purchases DESC
    """)
    products = cursor.fetchall()
    conn.close()

    return render_template("admin_purchases.html", products=products)



@app.route("/order_now/<int:product_id>/<int:variant_id>", methods=["POST"])
def order_now(product_id, variant_id):
    if "user_id" not in session:
        flash("Please login to order.", "error")
        return redirect(url_for("login"))

    quantity = request.form.get("quantity", 1)
    try:
        quantity = int(quantity)
        if quantity < 1:
            quantity = 1
    except ValueError:
        quantity = 1

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Fetch product + variant info
    cursor.execute("""
        SELECT p.id AS product_id, p.name AS product_name, p.price,
               v.id AS variant_id, v.color, v.image_url, v.stock
        FROM products p
        JOIN product_variants v ON v.id=%s
        WHERE p.id=%s
    """, (variant_id, product_id))
    item = cursor.fetchone()
    conn.close()

    if not item:
        flash("Product not found.", "error")
        return redirect(url_for("index"))

    # Store the single-item order in session for checkout
    session["order_now"] = {
        "product_id": item["product_id"],
        "variant_id": item["variant_id"],
        "quantity": quantity,
        "image_url": item["image_url"].split('/')[-1] if item["image_url"] else None,
        "price": item["price"],
        "color": item["color"],
        "product_name": item["product_name"]
    }

    return redirect(url_for("checkout_now"))



@app.route("/checkout_order_now", methods=["GET", "POST"])
def checkout_order_now():
    if "user_id" not in session:
        flash("Please login to checkout.", "error")
        return redirect(url_for("login"))

    order_item = session.get('order_now_item')
    if not order_item:
        flash("No item to checkout.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("""
        SELECT p.id AS product_id, p.name AS product_name, p.price,
               v.id AS variant_id, v.color, v.stock, v.image_url
        FROM products p
        JOIN product_variants v ON v.product_id = p.id
        WHERE p.id=%s AND v.id=%s
    """, (order_item['product_id'], order_item['variant_id']))
    item = cursor.fetchone()
    conn.close()

    if item:
        item['quantity'] = order_item['quantity']

    return render_template("checkout.html", items=[item])


@app.route("/cart")
def cart():
    if "user_id" not in session:
        flash("Please login to view your cart.", "error")
        return redirect(url_for("login"))

    user_id = session["user_id"]
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Remove cart items where the product is deleted or missing
    cursor.execute("""
        DELETE c
        FROM cart c
        LEFT JOIN products p ON c.product_id = p.id
        WHERE c.user_id=%s AND (p.id IS NULL OR p.is_deleted=1)
    """, (user_id,))
    conn.commit()

    # Fetch remaining cart items
    cursor.execute("""
        SELECT c.id as cart_id, c.quantity, p.name, p.price, v.color, v.stock, v.image_url
        FROM cart c
        JOIN products p ON c.product_id = p.id
        JOIN product_variants v ON c.variant_id = v.id
        WHERE c.user_id=%s
    """, (user_id,))
    items = cursor.fetchall()
    conn.close()

    return render_template("cart.html", items=items)


@app.route("/remove_from_cart/<int:cart_id>")
def remove_from_cart(cart_id):
    if "user_id" not in session:
        flash("Please login first.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM cart WHERE id=%s AND user_id=%s", (cart_id, session["user_id"]))
    conn.commit()
    conn.close()

    flash("Item removed from cart.", "info")
    return redirect(url_for("cart"))


@app.route("/send_message/<int:product_id>/<int:seller_id>", methods=["POST"])
def send_message(product_id, seller_id):
    if "user_id" not in session:
        flash("Please login to send messages.", "error")
        return redirect(url_for("login"))

    message = request.form["message"]
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
        INSERT INTO messages (product_id, sender_id, receiver_id, message)
        VALUES (%s, %s, %s, %s)
    """, (product_id, session["user_id"], seller_id, message))
    conn.commit()
    conn.close()

    flash("Message sent to seller!", "success")
    return redirect(url_for("product_detail", product_id=product_id))

@app.route("/product/<int:product_id>")
def product_detail(product_id):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Fetch product
    cursor.execute("""
        SELECT p.*, u.username, u.id AS seller_id
        FROM products p
        JOIN users u ON p.user_id = u.id
        WHERE p.id = %s
    """, (product_id,))
    product = cursor.fetchone()

    if not product:
        conn.close()
        flash("Product not found.", "error")
        return redirect(url_for("index"))

    # Fetch product variants
    cursor.execute("""
        SELECT id, color, stock, image_url
        FROM product_variants
        WHERE product_id = %s
    """, (product_id,))
    variants = cursor.fetchall()

    # ✅ Fetch reviews for this product
    cursor.execute("""
        SELECT r.rating, r.comment, r.created_at, u.username
        FROM reviews r
        JOIN users u ON r.buyer_id = u.id
        WHERE r.product_id = %s
        ORDER BY r.created_at DESC
    """, (product_id,))
    reviews = cursor.fetchall()

    # ✅ Compute average rating
    avg_rating = round(sum([r["rating"] for r in reviews]) / len(reviews), 1) if reviews else None

    # ✅ Check if current user can leave a review
    can_review = False
    eligible_order_id = None
    if "user_id" in session:
        cursor.execute("""
            SELECT o.id
            FROM orders o
            WHERE o.buyer_id = %s
              AND o.product_id = %s
              AND o.delivery_status = 'delivered'
              AND NOT EXISTS (
                  SELECT 1 FROM reviews r
                  WHERE r.order_id = o.id AND r.buyer_id = %s
              )
            LIMIT 1
        """, (session["user_id"], product_id, session["user_id"]))
        order = cursor.fetchone()
        if order:
            can_review = True
            eligible_order_id = order["id"]

    conn.close()

    return render_template(
        "product_detail.html",
        product=product,
        variants=variants,
        reviews=reviews,
        avg_rating=avg_rating,
        can_review=can_review,
        eligible_order_id=eligible_order_id
    )



@app.route("/chat/<int:product_id>/<int:other_user_id>", methods=["GET", "POST"])
def chat(product_id, other_user_id):
    if "user_id" not in session:
        flash("Please login to access chat.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Get product info
    cursor.execute("SELECT * FROM products WHERE id=%s", (product_id,))
    product = cursor.fetchone()

    # Fetch conversation between logged in user and other user
    cursor.execute("""
        SELECT m.*, u.username AS sender_name
        FROM messages m
        JOIN users u ON m.sender_id = u.id
        WHERE m.product_id=%s 
          AND ((m.sender_id=%s AND m.receiver_id=%s) OR (m.sender_id=%s AND m.receiver_id=%s))
        ORDER BY m.created_at ASC
    """, (product_id, session["user_id"], other_user_id, other_user_id, session["user_id"]))
    messages = cursor.fetchall()

    if request.method == "POST":
        msg = request.form["message"]
        cursor.execute("""
            INSERT INTO messages (product_id, sender_id, receiver_id, message)
            VALUES (%s, %s, %s, %s)
        """, (product_id, session["user_id"], other_user_id, msg))
        conn.commit()
        return redirect(url_for("chat", product_id=product_id, other_user_id=other_user_id))

    conn.close()
    return render_template("chat.html", product=product, messages=messages, other_user_id=other_user_id)




@app.route("/seller_dashboard")
def seller_dashboard():
    if "user_id" not in session or not session.get("is_seller"):
        flash("You must be a seller to access this page.", "error")
        return redirect(url_for("index"))

    selected_category = request.args.get("category")
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Fetch active products
    if selected_category:
        cursor.execute("""
            SELECT * FROM products
            WHERE user_id=%s AND is_deleted=0 AND category=%s
            ORDER BY name
        """, (session["user_id"], selected_category))
    else:
        cursor.execute("""
            SELECT * FROM products
            WHERE user_id=%s AND is_deleted=0
            ORDER BY category, name
        """, (session["user_id"],))
    products = cursor.fetchall()

    out_of_stock_products = []

    for product in products:
        # Fetch variants
        cursor.execute("SELECT * FROM product_variants WHERE product_id=%s", (product["id"],))
        variants = cursor.fetchall()

        # Precompute full image URLs for all variants
        for v in variants:
            if v.get("image_url"):
                v["full_url"] = url_for('static', filename='images/' + v["image_url"])
            else:
                v["full_url"] = None

        product["variants"] = variants

        # Main product image = first variant with image
        product["image_url"] = None
        for v in variants:
            if v.get("full_url"):
                product["image_url"] = v["full_url"]
                break

        # Check out-of-stock
        for v in variants:
            if v["stock"] <= 0:
                out_of_stock_products.append(product["id"])
                break

    # Fetch chats only for active products
    cursor.execute("""
        SELECT m.sender_id AS buyer_id, u.username AS buyer_name,
               m.product_id, p.name AS product_name,
               m.message AS last_message, m.created_at AS last_time
        FROM messages m
        JOIN users u ON m.sender_id = u.id
        JOIN products p ON m.product_id = p.id
        WHERE m.receiver_id = %s
          AND p.is_deleted = 0
          AND m.id = (
              SELECT MAX(id) FROM messages 
              WHERE sender_id = m.sender_id 
                AND product_id = m.product_id
                AND receiver_id = %s
          )
        ORDER BY m.created_at DESC
    """, (session["user_id"], session["user_id"]))
    chats = cursor.fetchall()

    conn.close()
    return render_template(
        "seller_dashboard.html",
        products=products,
        chats=chats,
        selected_category=selected_category,
        out_of_stock_products=out_of_stock_products
    )



@app.route("/add_product", methods=["GET", "POST"])
def add_product():
    if "user_id" not in session or not session.get("is_seller"):
        flash("You must be a seller to add products.", "error")
        return redirect(url_for("index"))

    if request.method == "POST":
        name = request.form["name"]
        description = request.form["description"]
        price = request.form["price"]
        category = request.form["category"]

        variant_colors = request.form.getlist("variant_color[]")
        variant_stocks = request.form.getlist("variant_stock[]")
        variant_images = request.files.getlist("variant_image[]")
        variant_urls = request.form.getlist("variant_image_url[]")  # optional external URLs

        conn = get_db_connection()
        cursor = conn.cursor()

        # Insert main product
        cursor.execute(
            "INSERT INTO products (user_id, name, description, price, category) VALUES (%s,%s,%s,%s,%s)",
            (session["user_id"], name, description, price, category)
        )
        product_id = cursor.lastrowid

        # Insert variants
        for i, (color, stock) in enumerate(zip(variant_colors, variant_stocks)):
            image_file = variant_images[i] if i < len(variant_images) else None
            image_url = None

            if image_file and image_file.filename:
                # Save uploaded file (handle .jfif too)
                filename = save_image(image_file)  # your existing save_image function
                image_url = filename
            elif i < len(variant_urls) and variant_urls[i].strip():
                # Use external URL if provided
                image_url = variant_urls[i].strip()

            cursor.execute(
                "INSERT INTO product_variants (product_id, color, stock, image_url) VALUES (%s,%s,%s,%s)",
                (product_id, color, stock, image_url)
            )

        conn.commit()
        conn.close()

        flash("Product added successfully!", "success")
        return redirect(url_for("seller_dashboard"))

    return render_template("add_product.html")


@app.route("/variant_stock/<int:variant_id>")
def variant_stock(variant_id):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT stock, image_url, price FROM product_variants WHERE id=%s", (variant_id,))
    variant = cursor.fetchone()
    conn.close()

    if variant:
        return jsonify({
            "stock": variant["stock"],
            "image_url": variant["image_url"],
            "price": variant["price"]
        })
    return jsonify({"error": "Variant not found"}), 404

@app.route("/seller/edit_product/<int:product_id>", methods=["GET", "POST"])
def edit_product(product_id):
    if "user_id" not in session or not session.get("is_seller"):
        flash("Only sellers can edit products.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Get main product
    cursor.execute("SELECT * FROM products WHERE id=%s AND user_id=%s", (product_id, session["user_id"]))
    product = cursor.fetchone()

    if not product:
        conn.close()
        flash("Product not found or not yours.", "error")
        return redirect(url_for("seller_dashboard"))

    # Get product variants
    cursor.execute("SELECT * FROM product_variants WHERE product_id=%s", (product_id,))
    variants = cursor.fetchall()

    if request.method == "POST":
        name = request.form["name"]
        description = request.form["description"]
        price = request.form["price"]
        category = request.form["category"]

        variant_ids = request.form.getlist("variant_id[]")
        variant_colors = request.form.getlist("variant_color[]")
        variant_stocks = request.form.getlist("variant_stock[]")
        variant_files = request.files.getlist("variant_image[]")

        # Delete removed variants
        delete_ids = request.form.getlist("delete_variant_ids[]")
        if delete_ids:
            cursor.execute(
                f"DELETE FROM product_variants WHERE id IN ({','.join(['%s']*len(delete_ids))})",
                tuple(delete_ids)
            )

        # Update main product
        cursor.execute("""
            UPDATE products
            SET name=%s, description=%s, price=%s, category=%s
            WHERE id=%s AND user_id=%s
        """, (name, description, price, category, product_id, session["user_id"]))

        # Update or insert variants
        for i, (vid, color, stock) in enumerate(zip(variant_ids, variant_colors, variant_stocks)):
            file = variant_files[i] if i < len(variant_files) else None

            if file and file.filename:
                filename = save_image(file)
                image_url = filename
            else:
                image_url = None if vid == "new" else variants[i]["image_url"]

            if vid == "new":
                cursor.execute("""
                    INSERT INTO product_variants (product_id, color, stock, image_url)
                    VALUES (%s, %s, %s, %s)
                """, (product_id, color, stock, image_url))
            else:
                cursor.execute("""
                    UPDATE product_variants
                    SET color=%s, stock=%s, image_url=%s
                    WHERE id=%s AND product_id=%s
                """, (color, stock, image_url, vid, product_id))

        conn.commit()
        conn.close()
        flash("Product updated successfully!", "success")
        return redirect(url_for("seller_dashboard"))

    conn.close()
    return render_template("edit_product.html", product=product, variants=variants)



@app.route("/seller/delete_product/<int:product_id>")
def delete_product(product_id):
    if "user_id" not in session or not session.get("is_seller"):
        flash("Only sellers can delete products.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Check if product has ongoing orders
    cursor.execute("UPDATE products SET is_deleted=1, is_featured=0 WHERE id=%s", (product_id,))

    cursor.execute("""
        SELECT COUNT(*) AS count
        FROM orders
        WHERE product_id=%s
          AND status IN ('pending', 'approved')
    """, (product_id,))
    result = cursor.fetchone()

    if result["count"] > 0:
        flash("Cannot delete this product. There are ongoing orders.", "error")
        conn.close()
        return redirect(url_for("seller_dashboard"))

    # Soft delete → mark product as archived
    cursor.execute("""
        UPDATE products
        SET is_deleted = 1
        WHERE id=%s AND user_id=%s
    """, (product_id, session["user_id"]))

    conn.commit()
    conn.close()

    flash("Product archived successfully!", "success")
    return redirect(url_for("seller_dashboard"))

@app.route("/apply_seller", methods=["GET", "POST"])
def apply_seller():
    if "user_id" not in session or session.get("role") != "user":
        flash("Only normal users can apply to become sellers.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Fetch current user info
    cursor.execute("SELECT * FROM users WHERE id=%s", (session["user_id"],))
    user = cursor.fetchone()

    # ✅ Check if profile info is complete
    if not user["email"] or not user["address"] or not user["phone"]:
        conn.close()
        flash("Please complete your profile (email, address, phone) before applying as a seller.", "error")
        return redirect(url_for("profile"))

    if request.method == "POST":
        email = request.form["email"]
        address = request.form["address"]
        phone = request.form["phone"]
        store_name = request.form["store_name"]
        product_genre = request.form["product_genre"]

        # Insert new seller application
        cursor.execute("""
            INSERT INTO seller_applications 
            (user_id, email, address, phone, store_name, product_genre, status)
            VALUES (%s, %s, %s, %s, %s, %s, 'pending')
        """, (session["user_id"], email, address, phone, store_name, product_genre))
        conn.commit()
        conn.close()

        flash("Your application has been submitted. Please wait for admin approval.", "success")
        return redirect(url_for("profile"))

    conn.close()
    return render_template("apply_seller.html", user=user)

@app.route("/admin_dashboard")
def admin_dashboard():
    if "user_id" not in session or session.get("role") != "admin":
        flash("Access denied. Admins only.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Fetch seller applications, excluding rejected ones
    cursor.execute("""
        SELECT sa.id, u.username, u.email, sa.store_name, sa.product_genre, sa.status
        FROM seller_applications sa
        JOIN users u ON sa.user_id = u.id
        WHERE sa.status != 'rejected'
    """)
    applications = cursor.fetchall()
    conn.close()

    return render_template("admin_dashboard.html", applications=applications)


@app.route("/admin/approve/<int:app_id>")
def approve_seller(app_id):
    if "user_id" not in session or session.get("role") != "admin":
        flash("Access denied. Admins only.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Get user_id of the application
    cursor.execute("SELECT user_id FROM seller_applications WHERE id=%s", (app_id,))
    app = cursor.fetchone()

    if app:
        user_id = app[0]
        cursor.execute("UPDATE users SET is_seller=1 WHERE id=%s", (user_id,))
        cursor.execute("UPDATE seller_applications SET status='approved' WHERE id=%s", (app_id,))
        conn.commit()
        flash("Seller approved successfully!", "success")
    else:
        flash("Application not found.", "error")

    conn.close()
    return redirect(url_for("admin_dashboard"))

@app.route("/admin/reject/<int:app_id>")
def reject_seller(app_id):
    if "user_id" not in session or session.get("role") != "admin":
        flash("Access denied. Admins only.", "error")
        return redirect(url_for("index"))

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE seller_applications SET status='rejected' WHERE id=%s", (app_id,))
    conn.commit()
    conn.close()
    flash("Seller application rejected.", "info")
    return redirect(url_for("admin_dashboard"))

@app.route("/check_current_password")
def check_current_password():
    if "user_id" not in session:
        return {"valid": False}  # Not logged in

    current_password = request.args.get("current_password", "")
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT password FROM users WHERE id=%s", (session["user_id"],))
    user_data = cursor.fetchone()
    conn.close()

    if user_data and user_data["password"] == current_password:
        return {"valid": True}
    return {"valid": False}

@app.route("/profile", methods=["GET", "POST"])
def profile():
    if "user_id" not in session:
        flash("Please log in to access profile.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Fetch user data
    cursor.execute("SELECT * FROM users WHERE id = %s", (session["user_id"],))
    user = cursor.fetchone()

    # Check for pending seller application
    cursor.execute("SELECT id FROM seller_applications WHERE user_id=%s AND status='pending'",
                   (session["user_id"],))
    pending = cursor.fetchone()
    if pending:
        user["has_pending_app"] = True

    if request.method == "POST":

        # --- Update Info ---
        if "update_info" in request.form:
            email = request.form.get("email")
            address = request.form.get("address")
            phone = request.form.get("phone")

            cursor.execute("""
                UPDATE users SET email=%s, address=%s, phone=%s
                WHERE id=%s
            """, (email, address, phone, session["user_id"]))
            conn.commit()
            flash("Profile updated!", "success")

        # --- Change Password ---
        elif "change_password" in request.form:
            current_password = request.form.get("current_password")
            new_password = request.form.get("new_password")

            # Fetch current password from DB
            cursor.execute("SELECT password FROM users WHERE id=%s", (session["user_id"],))
            user_data = cursor.fetchone()

            if not user_data or user_data["password"] != current_password:
                flash("Current password is incorrect.", "error")
            else:
                # Validate new password
                errors = []
                if len(new_password) < 7:
                    errors.append("Password must be at least 7 characters.")
                if not re.search(r"[A-Z]", new_password):
                    errors.append("Password must contain at least one uppercase letter.")
                if not re.search(r"\d", new_password):
                    errors.append("Password must contain at least one number.")

                if errors:
                    for err in errors:
                        flash(err, "error")
                else:
                    cursor.execute("UPDATE users SET password=%s WHERE id=%s",
                                (new_password, session["user_id"]))
                    conn.commit()
                    flash("Password changed successfully!", "success")

        # --- Upload Profile Image ---
        elif "upload_image" in request.form:
            file = request.files.get("profile_image")
            if not file or file.filename == "":
                flash("No file selected.", "error")
            else:
                image_url = save_image(file)
                if image_url:
                    # Delete old profile image file (optional cleanup)
                    old_image = user.get("profile_image")
                    if old_image and os.path.exists(old_image.lstrip("/")):
                        try:
                            os.remove(old_image.lstrip("/"))
                        except Exception:
                            pass

                    cursor.execute("UPDATE users SET profile_image=%s WHERE id=%s",
                                   (image_url, session["user_id"]))
                    conn.commit()
                    flash("Profile image updated!", "success")
                else:
                    flash("Invalid file type.", "error")

        # --- Remove Profile Image ---
        elif "remove_image" in request.form:
            old_image = user.get("profile_image")
            if old_image:
                # Delete file from disk
                file_path = old_image.lstrip("/")
                if os.path.exists(file_path):
                    try:
                        os.remove(file_path)
                    except Exception:
                        pass

                cursor.execute("UPDATE users SET profile_image=NULL WHERE id=%s",
                               (session["user_id"],))
                conn.commit()
                flash("Profile image removed.", "success")
            else:
                flash("No profile image to remove.", "info")

        return redirect(url_for("profile"))

    conn.close()
    return render_template("profile.html", user=user)



@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]

        # ✅ Server-side check if username is taken
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id FROM users WHERE BINARY username=%s", (username,))
        existing = cursor.fetchone()
        if existing:
            conn.close()
            flash("Username is already taken!", "error")
            return redirect(url_for("register"))

        # ✅ Password validation
        errors = []
        if len(password) < 7:
            errors.append("Password must be at least 7 characters.")
        if not re.search(r"[A-Z]", password):
            errors.append("Password must contain at least one uppercase letter.")
        if not re.search(r"\d", password):
            errors.append("Password must contain at least one number.")

        if errors:
            for err in errors:
                flash(err, "error")
            conn.close()
            return redirect(url_for("register"))

        try:
            cursor.execute(
                "INSERT INTO users (username, password) VALUES (%s, %s)",
                (username, password)
            )
            conn.commit()
            flash("Registration successful! Please login.", "success")
            return redirect(url_for("login"))
        except mysql.connector.IntegrityError:
            flash("Username already exists!", "error")
        finally:
            conn.close()

    return render_template("register.html")

@app.route("/check_username")
def check_username():
    username = request.args.get("username", "")

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT id FROM users WHERE BINARY username=%s", (username,))
    exists = cursor.fetchone() is not None
    conn.close()

    return {"available": not exists}

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]

        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)

        # ✅ Use BINARY for case-sensitive comparison
        cursor.execute(
            "SELECT * FROM users WHERE BINARY username=%s AND BINARY password=%s",
            (username, password)
        )

        user = cursor.fetchone()
        conn.close()

        if user:
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["is_seller"] = user["is_seller"]
            session["role"] = user["role"]

            flash("Login successful!", "success")

            if user["role"] == "admin":
                return redirect(url_for("admin_dashboard"))
            elif user["role"] == "rider":
                return redirect(url_for("rider_dashboard"))
            else:
                return redirect(url_for("index"))
        else:
            flash("Invalid username or password. (Case-sensitive)", "error")

    return render_template("login.html")


@app.route("/admin/create_rider", methods=["GET", "POST"])
def create_rider():
    if "role" not in session or session["role"] != "admin":
        flash("Unauthorized access.", "error")
        return redirect(url_for("login"))

    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO users (username, password, role) VALUES (%s, %s, 'rider')",
                       (username, password))
        conn.commit()
        conn.close()

        flash("Rider account created successfully!", "success")
        return redirect(url_for("admin_dashboard"))

    return render_template("create_rider.html")

@app.route("/rider/dashboard")
def rider_dashboard():
    # ✅ check using role instead of is_rider
    if "user_id" not in session or session.get("role") != "rider":
        flash("You must be logged in as a rider.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # Available orders (visible to all riders)
    cursor.execute("""
        SELECT o.id AS order_id, o.quantity, o.delivery_status,
               u.username AS buyer_name, u.address, u.phone,
               p.name AS product_name, p.price, o.image_url
        FROM orders o
        JOIN users u ON o.buyer_id = u.id
        JOIN products p ON o.product_id = p.id
        WHERE o.delivery_status = 'ready_for_delivery'
          AND o.rider_id IS NULL
        ORDER BY o.id DESC
    """)
    available_orders = cursor.fetchall()

    # Orders claimed by the logged-in rider
    cursor.execute("""
        SELECT o.id AS order_id, o.quantity, o.delivery_status,
               u.username AS buyer_name, u.address, u.phone,
               p.name AS product_name, p.price, o.image_url
        FROM orders o
        JOIN users u ON o.buyer_id = u.id
        JOIN products p ON o.product_id = p.id
        WHERE o.rider_id = %s
          AND o.delivery_status IN ('out_for_delivery', 'ready_for_delivery')
        ORDER BY o.id DESC
    """, (session["user_id"],))
    my_deliveries = cursor.fetchall()

    conn.close()

    return render_template(
        "rider_dashboard.html",
        available_orders=available_orders,
        my_deliveries=my_deliveries
    )


@app.route("/rider/claim/<int:order_id>")
def rider_claim(order_id):
    if "user_id" not in session or session.get("role") != "rider":
        flash("You must be logged in as a rider.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # ✅ Rider just claims it; still in ready_for_delivery state
    cursor.execute("""
        UPDATE orders
        SET rider_id = %s,
            delivery_status = 'ready_for_delivery',
            status = 'ready_to_delivery'
        WHERE id = %s
          AND delivery_status = 'ready_for_delivery'
          AND rider_id IS NULL
    """, (session["user_id"], order_id))

    if cursor.rowcount == 0:
        flash("Sorry, this delivery has already been claimed.", "warning")
    else:
        flash("You have claimed this delivery! Order is now ready for delivery.", "success")

    conn.commit()
    conn.close()
    return redirect(url_for("rider_dashboard"))

@app.route("/seller/completed_orders")
def seller_completed_orders():
    if "user_id" not in session or not session.get("is_seller"):
        flash("Please login as a seller to view your completed orders.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    # ✅ Fetch only orders that belong to this seller and are marked as delivered
    cursor.execute("""
        SELECT 
            o.id AS order_id,
            u.username AS buyer_name,
            p.name AS product_name,
            o.image_url,
            v.color,
            o.quantity,
            o.payment_method,
            o.status,
            o.delivery_status,
            p.price
        FROM orders o
        JOIN products p ON o.product_id = p.id
        JOIN product_variants v ON o.variant_id = v.id
        JOIN users u ON o.buyer_id = u.id
        WHERE p.user_id = %s
          AND o.delivery_status = 'delivered'
        ORDER BY o.id DESC
    """, (session["user_id"],))

    completed_orders = cursor.fetchall()
    conn.close()

    return render_template("seller_completed_orders.html", orders=completed_orders)

@app.route("/rider/complete/<int:order_id>")
def rider_complete(order_id):
    if "user_id" not in session or session.get("role") != "rider":
        flash("You must be logged in as a rider.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Rider marks the order as delivered
    cursor.execute("""
        UPDATE orders
        SET delivery_status = 'delivered'
        WHERE id = %s
          AND rider_id = %s
          AND delivery_status = 'out_for_delivery'
    """, (order_id, session["user_id"]))

    if cursor.rowcount == 0:
        flash("Unable to mark as delivered. Check the current status.", "warning")
    else:
        flash("Order marked as delivered. Buyer has been notified.", "success")

    conn.commit()
    conn.close()
    return redirect(url_for("rider_dashboard"))


@app.route("/rider/return_to_seller/<int:order_id>")
def rider_return_to_seller(order_id):
    # Ensure the user is a rider
    if "user_id" not in session or session.get("role") != "rider":
        flash("You must be logged in as a rider.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Update the delivery status back to 'returned_to_seller'
    cursor.execute("""
        UPDATE orders
        SET delivery_status = 'returned_to_seller',
            rider_id = NULL  -- Unassign the rider so the seller can manage it again
        WHERE id = %s
          AND rider_id = %s
          AND delivery_status = 'out_for_delivery'
    """, (order_id, session["user_id"]))

    if cursor.rowcount == 0:
        flash("⚠️ Unable to return this order. Check its current status.", "warning")
    else:
        flash("✅ Order returned to the seller successfully.", "success")

    conn.commit()
    conn.close()

    return redirect(url_for("rider_dashboard"))

@app.route("/rider/out_for_delivery/<int:order_id>")
def rider_out_for_delivery(order_id):
    if "user_id" not in session or session.get("role") != "rider":
        flash("You must be logged in as a rider.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # Rider changes delivery status to out_for_delivery
    cursor.execute("""
        UPDATE orders
        SET delivery_status = 'out_for_delivery'
        WHERE id = %s
          AND rider_id = %s
          AND delivery_status = 'ready_for_delivery'
    """, (order_id, session["user_id"]))

    if cursor.rowcount == 0:
        flash("Unable to update. Check if the order is ready for delivery.", "warning")
    else:
        flash("Buyer has been informed: Product is now out for delivery.", "success")

    conn.commit()
    conn.close()
    return redirect(url_for("rider_dashboard"))

@app.route("/rider/start_delivery/<int:order_id>")
def rider_start_delivery(order_id):
    if "user_id" not in session or session.get("role") != "rider":
        flash("You must be logged in as a rider.", "error")
        return redirect(url_for("login"))

    conn = get_db_connection()
    cursor = conn.cursor()

    # ✅ Change status to Out for Delivery
    cursor.execute("""
        UPDATE orders
        SET delivery_status = 'out_for_delivery'
        WHERE id = %s
          AND rider_id = %s
          AND delivery_status = 'ready_for_delivery'
    """, (order_id, session["user_id"]))

    if cursor.rowcount == 0:
        flash("Unable to mark as Out for Delivery. Check order status.", "warning")
    else:
        flash("Order is now Out for Delivery.", "success")

    conn.commit()
    conn.close()

    return redirect(url_for("rider_dashboard"))


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out successfully.", "info")
    return redirect(url_for("index"))

if __name__ == "__main__":
    app.run(debug=True)