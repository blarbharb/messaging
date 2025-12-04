# app.py
import os
import sqlite3
from datetime import datetime
from flask import (
    Flask, render_template, request, redirect, session,
    jsonify, send_from_directory, url_for, flash
)
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from flask_socketio import SocketIO, emit, join_room, leave_room

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "database.db")
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config["SECRET_KEY"] = "mega_chat_super_secret_2025"
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

# Use threading mode for compatibility
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="threading")


# ---------- DB HELPERS ----------
def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    c = conn.cursor()
    # users
    c.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT UNIQUE,
        username TEXT UNIQUE,
        password TEXT,
        theme TEXT DEFAULT '#7c3aed',
        online INTEGER DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)
    # blocks
    c.execute("""
    CREATE TABLE IF NOT EXISTS blocks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        blocker_id INTEGER,
        blocked_id INTEGER
    )
    """)
    # messages
    c.execute("""
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER,
        receiver_id INTEGER,
        content TEXT,
        filename TEXT,
        type TEXT DEFAULT 'text',
        status TEXT DEFAULT 'sent',
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
    )
    """)
    conn.commit()
    conn.close()

init_db()


# ---------- AUTH ROUTES ----------
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not email or not username or not password:
            flash("Please fill all fields.", "error")
            return render_template("register.html")

        hashed = generate_password_hash(password, method="pbkdf2:sha256")
        conn = get_db_connection()
        c = conn.cursor()
        try:
            c.execute(
                "INSERT INTO users (email, username, password) VALUES (?,?,?)",
                (email, username, hashed)
            )
            conn.commit()
        except sqlite3.IntegrityError:
            conn.close()
            flash("Email or username already exists.", "error")
            return render_template("register.html")
        conn.close()
        flash("Account created. Please log in.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT id, username, password FROM users WHERE email=?", (email,))
        row = c.fetchone()
        conn.close()
        if row and check_password_hash(row["password"], password):
            session["user_id"] = row["id"]
            session["username"] = row["username"]
            # set user online
            conn = get_db_connection()
            conn.execute("UPDATE users SET online=1 WHERE id=?", (row["id"],))
            conn.commit()
            conn.close()
            return redirect(url_for("inbox"))
        flash("Invalid login — make sure you registered and typed email/password correctly.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    uid = session.get("user_id")
    if uid:
        conn = get_db_connection()
        conn.execute("UPDATE users SET online=0 WHERE id=?", (uid,))
        conn.commit()
        conn.close()
    session.clear()
    return redirect(url_for("login"))


# ---------- PAGES ----------
@app.route("/")
def home():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return redirect(url_for("inbox"))


@app.route("/inbox")
def inbox():
    if "user_id" not in session:
        return redirect(url_for("login"))
    uid = session["user_id"]
    conn = get_db_connection()
    users = conn.execute("SELECT id, username, online, theme FROM users WHERE id!=? ORDER BY username", (uid,)).fetchall()
    conn.close()
    return render_template("inbox.html", users=users, current_user_id=uid)


@app.route("/chat/<int:other_id>")
def chat(other_id):
    if "user_id" not in session:
        return redirect(url_for("login"))
    uid = session["user_id"]
    conn = get_db_connection()
    other = conn.execute("SELECT id, username, theme FROM users WHERE id=?", (other_id,)).fetchone()
    if not other:
        conn.close()
        return "User not found", 404

    # check block: if other blocked me then I can't send (client will show notice)
    blocked_by_other = conn.execute(
        "SELECT 1 FROM blocks WHERE blocker_id=? AND blocked_id=?", (other_id, uid)
    ).fetchone() is not None
    blocked_by_me = conn.execute(
        "SELECT 1 FROM blocks WHERE blocker_id=? AND blocked_id=?", (uid, other_id)
    ).fetchone() is not None

    # load last 200 messages between both
    msgs = conn.execute("""
        SELECT m.*, s.username AS sender_username
        FROM messages m
        JOIN users s ON s.id = m.sender_id
        WHERE (sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?)
        ORDER BY timestamp ASC
        LIMIT 200
    """, (uid, other_id, other_id, uid)).fetchall()
    conn.close()

    history = [dict(row) for row in msgs]
    return render_template("chat.html",
                           other=other,
                           history=history,
                           blocked_by_other=blocked_by_other,
                           blocked_by_me=blocked_by_me,
                           current_theme=session.get("theme"))


@app.route("/settings", methods=["GET", "POST"])
def settings():
    if "user_id" not in session:
        return redirect(url_for("login"))
    uid = session["user_id"]
    conn = get_db_connection()
    if request.method == "POST":
        new_username = request.form.get("username", "").strip()
        new_password = request.form.get("password", "").strip()
        new_color = request.form.get("color", "").strip()
        # update fields
        if new_username:
            try:
                conn.execute("UPDATE users SET username=? WHERE id=?", (new_username, uid))
                session["username"] = new_username
            except sqlite3.IntegrityError:
                flash("Username already taken.", "error")
        if new_password:
            hashed = generate_password_hash(new_password, method="pbkdf2:sha256")
            conn.execute("UPDATE users SET password=? WHERE id=?", (hashed, uid))
        if new_color:
            conn.execute("UPDATE users SET theme=? WHERE id=?", (new_color, uid))
            session["theme"] = new_color
        conn.commit()
        flash("Settings saved.", "success")
    # load blocked list for display
    blocked_rows = conn.execute("SELECT b.blocked_id, u.username FROM blocks b JOIN users u ON u.id=b.blocked_id WHERE b.blocker_id=?", (uid,)).fetchall()
    user = conn.execute("SELECT username, theme FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    return render_template("settings.html", blocked=blocked_rows, user=user)


# ---------- API ----------

@app.route("/api/users")
def api_users():
    if "user_id" not in session:
        return jsonify([]), 401
    uid = session["user_id"]
    conn = get_db_connection()
    users = conn.execute("SELECT id, username, online, theme FROM users WHERE id!=? ORDER BY username", (uid,)).fetchall()
    conn.close()
    return jsonify([dict(u) for u in users])


@app.route("/api/block", methods=["POST"])
def api_block():
    if "user_id" not in session:
        return jsonify({"error": "auth"}), 401
    uid = session["user_id"]
    other = int(request.json.get("id"))
    conn = get_db_connection()
    if conn.execute("SELECT 1 FROM blocks WHERE blocker_id=? AND blocked_id=?", (uid, other)).fetchone() is None:
        conn.execute("INSERT INTO blocks (blocker_id, blocked_id) VALUES (?,?)", (uid, other))
        conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/unblock", methods=["POST"])
def api_unblock():
    if "user_id" not in session:
        return jsonify({"error": "auth"}), 401
    uid = session["user_id"]
    other = int(request.json.get("id"))
    conn = get_db_connection()
    conn.execute("DELETE FROM blocks WHERE blocker_id=? AND blocked_id=?", (uid, other))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/upload", methods=["POST"])
def api_upload():
    if "user_id" not in session:
        return jsonify({"error": "auth"}), 401
    if "file" not in request.files:
        return jsonify({"error": "no_file"}), 400
    f = request.files["file"]
    filename = secure_filename(f.filename)
    # avoid collisions
    name = f"{datetime.utcnow().timestamp():.0f}_{filename}"
    path = os.path.join(app.config["UPLOAD_FOLDER"], name)
    f.save(path)
    return jsonify({"url": url_for("uploaded_file", filename=name)})


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


# ---------- SOCKET.IO EVENTS ----------
def room_name(a, b):
    a_, b_ = sorted([int(a), int(b)])
    return f"room_{a_}_{b_}"

@socketio.on("connect")
def on_connect():
    uid = session.get("user_id")
    if uid:
        conn = get_db_connection()
        conn.execute("UPDATE users SET online=1 WHERE id=?", (uid,))
        conn.commit()
        conn.close()
        emit("presence", {"user_id": uid, "online": True}, broadcast=True)

@socketio.on("disconnect")
def on_disconnect():
    uid = session.get("user_id")
    if uid:
        conn = get_db_connection()
        conn.execute("UPDATE users SET online=0 WHERE id=?", (uid,))
        conn.commit()
        conn.close()
        emit("presence", {"user_id": uid, "online": False}, broadcast=True)

@socketio.on("join_chat")
def on_join_chat(data):
    uid = session.get("user_id")
    other = data.get("other")
    if not uid or other is None:
        return
    rn = room_name(uid, other)
    join_room(rn)

@socketio.on("typing")
def on_typing(data):
    uid = session.get("user_id")
    other = data.get("other")
    rn = room_name(uid, other)
    emit("typing", {"user_id": uid, "other": other}, room=rn, include_self=False)

@socketio.on("send_message")
def on_send_message(data):
    uid = session.get("user_id")
    other = int(data.get("other"))
    content = data.get("content", "")
    file_url = data.get("file_url")
    # check block: if other blocked me, return blocked event to sender
    conn = get_db_connection()
    blocked = conn.execute("SELECT 1 FROM blocks WHERE blocker_id=? AND blocked_id=?", (other, uid)).fetchone() is not None
    if blocked:
        emit("blocked", {"msg": "You are blocked by this user."}, room=request.sid)
        conn.close()
        return
    # insert message
    c = conn.cursor()
    if file_url:
        c.execute("INSERT INTO messages (sender_id, receiver_id, filename, type, status) VALUES (?,?,?,?,?)",
                  (uid, other, file_url, "file", "sent"))
    else:
        c.execute("INSERT INTO messages (sender_id, receiver_id, content, type, status) VALUES (?,?,?,?,?)",
                  (uid, other, content, "text", "sent"))
    msg_id = c.lastrowid
    conn.commit()
    # fetch sender username
    sender_row = conn.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
    sender_username = sender_row["username"] if sender_row else "Unknown"
    conn.close()
    rn = room_name(uid, other)
    payload = {
        "id": msg_id,
        "sender_id": uid,
        "sender_username": sender_username,
        "receiver_id": other,
        "content": content,
        "file_url": file_url,
        "type": "file" if file_url else "text",
        "timestamp": datetime.utcnow().isoformat()
    }
    emit("new_message", payload, room=rn)
    # also emit to the other room orientation for convenience
    emit("new_message", payload, room=rn)

@socketio.on("message_read")
def on_message_read(data):
    msg_id = int(data.get("id"))
    conn = get_db_connection()
    conn.execute("UPDATE messages SET status='read' WHERE id=?", (msg_id,))
    conn.commit()
    # get msg row to determine room
    row = conn.execute("SELECT sender_id, receiver_id FROM messages WHERE id=?", (msg_id,)).fetchone()
    conn.close()
    if row:
        rn = room_name(row["sender_id"], row["receiver_id"])
        emit("message_read", {"id": msg_id}, room=rn)


# ---------- RUN ----------
if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=5000, debug=True)
