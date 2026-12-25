import hashlib
import io
import json
import os
import re
import sqlite3
from datetime import datetime
from functools import wraps

from flask import (
    Flask,
    jsonify,
    request,
    send_file,
    send_from_directory,
)
from google import genai
from google.genai import types
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(APP_DIR, "bilimsinov.db"))
UPLOAD_DIR = os.path.join(APP_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

ADMIN_PASS = os.environ.get("ADMIN_PASS", "Matematik20")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "bs_default_token_change_me")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "bilimsinov-secret-key")
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            is_open INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            section_id INTEGER NOT NULL,
            prompt TEXT NOT NULL,
            correct_answer TEXT NOT NULL DEFAULT '',
            image_path TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (section_id) REFERENCES sections(id) ON DELETE CASCADE
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_name TEXT NOT NULL,
            norm_name TEXT NOT NULL,
            section_id INTEGER NOT NULL,
            score REAL NOT NULL DEFAULT 0,
            comment TEXT NOT NULL DEFAULT '',
            answers_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            FOREIGN KEY (section_id) REFERENCES sections(id) ON DELETE CASCADE
        )
        """
    )
    # Boshlang'ich bo'lim (agar bo'sh bo'lsa)
    existing = cur.execute("SELECT COUNT(*) AS c FROM sections").fetchone()["c"]
    if existing == 0:
        cur.execute(
            "INSERT INTO sections (name, is_open, created_at) VALUES (?, 1, ?)",
            ("Tenglamalar sistemasi", datetime.utcnow().isoformat()),
        )
    conn.commit()
    conn.close()


init_db()


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def is_admin_request() -> bool:
    token = request.headers.get("X-Admin-Token", "").strip()
    if token and ADMIN_TOKEN and token == ADMIN_TOKEN:
        return True
    auth_pass = request.headers.get("X-Admin-Pass", "").strip()
    if auth_pass and ADMIN_PASS and auth_pass == ADMIN_PASS:
        return True
    return False


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_admin_request():
            return jsonify({"error": "Admin ruxsati talab qilinadi"}), 401
        return fn(*args, **kwargs)

    return wrapper


def grade_with_gemini(section_name: str, items: list[dict]) -> tuple[float, str]:
    if not GEMINI_API_KEY:
        return 0.0, "GEMINI_API_KEY sozlanmagan; keyinroq qayta tekshiring."

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        payload = {
            "section": section_name,
            "items": items,
            "instructions": (
                "Har bir masalani o'quvchi javobi va to'g'ri javob bilan solishtirib baholang. "
                "Umumiy ballni 0 dan 100 gacha hisoblang. "
                "Javobni faqat JSON formatda qaytaring: "
                '{"score": 0..100, "comment": "qisqa ozbekcha izoh"}'
            ),
        }
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=json.dumps(payload, ensure_ascii=False),
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )
        raw_text = (response.text or "").strip()
        data = json.loads(raw_text)
        score = float(data.get("score", 0))
        score = max(0.0, min(100.0, score))
        comment = str(data.get("comment", "Baholandi.")).strip()
        return score, comment
    except Exception as exc:
        err_msg = str(exc).strip()
        if len(err_msg) > 180:
            err_msg = err_msg[:180] + "..."
        return 0.0, f"AI vaqtincha javob bermadi ({err_msg}); keyinroq qayta tekshiring."


@app.route("/")
def index():
    return INDEX_HTML


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    safe_name = os.path.basename(filename)
    return send_from_directory(UPLOAD_DIR, safe_name)


@app.post("/api/admin/login")
def admin_login():
    data = request.get_json(silent=True) or {}
    password = (data.get("password") or "").strip()
    if not password or password != ADMIN_PASS:
        return jsonify({"error": "Parol noto'g'ri"}), 401
    return jsonify({"ok": True, "token": ADMIN_TOKEN})


@app.get("/api/sections")
def list_sections():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, name, is_open, created_at FROM sections ORDER BY id ASC"
    ).fetchall()
    conn.close()
    return jsonify(
        [
            {
                "id": r["id"],
                "name": r["name"],
                "is_open": bool(r["is_open"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    )


@app.post("/api/sections")
@require_admin
def create_section():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Bo'lim nomini kiriting"}), 400

    conn = get_db()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO sections (name, is_open, created_at) VALUES (?, 1, ?)",
            (name, datetime.utcnow().isoformat()),
        )
        conn.commit()
        sec_id = cur.lastrowid
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "Bunday bo'lim allaqachon mavjud"}), 409

    row = conn.execute(
        "SELECT id, name, is_open, created_at FROM sections WHERE id = ?",
        (sec_id,),
    ).fetchone()
    conn.close()
    return jsonify(
        {
            "id": row["id"],
            "name": row["name"],
            "is_open": bool(row["is_open"]),
            "created_at": row["created_at"],
        }
    ), 201


@app.post("/api/sections/toggle")
@require_admin
def toggle_section():
    data = request.get_json(silent=True) or {}
    section_id = data.get("section_id")
    if section_id is None:
        return jsonify({"error": "section_id majburiy"}), 400

    conn = get_db()
    row = conn.execute(
        "SELECT id, name, is_open FROM sections WHERE id = ?",
        (int(section_id),),
    ).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Bo'lim topilmadi"}), 404

    if "is_open" in data and data["is_open"] is not None:
        new_status = 1 if bool(data["is_open"]) else 0
    else:
        new_status = 0 if row["is_open"] else 1

    conn.execute(
        "UPDATE sections SET is_open = ? WHERE id = ?",
        (new_status, row["id"]),
    )
    conn.commit()
    conn.close()
    return jsonify(
        {
            "id": row["id"],
            "name": row["name"],
            "is_open": bool(new_status),
        }
    )


@app.get("/api/questions")
def list_questions():
    section_id = request.args.get("section_id", type=int)
    conn = get_db()
    if section_id:
        rows = conn.execute(
            "SELECT id, section_id, prompt, correct_answer, image_path FROM questions WHERE section_id = ? ORDER BY id ASC",
            (section_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id, section_id, prompt, correct_answer, image_path FROM questions ORDER BY id ASC"
        ).fetchall()
    conn.close()

    include_answers = is_admin_request()
    result = []
    for r in rows:
        item = {
            "id": r["id"],
            "section_id": r["section_id"],
            "prompt": r["prompt"],
            "image_url": f"/uploads/{r['image_path']}" if r["image_path"] else None,
        }
        if include_answers:
            item["correct_answer"] = r["correct_answer"]
        result.append(item)
    return jsonify(result)


@app.post("/api/questions")
@require_admin
def create_question():
    section_id = request.form.get("section_id", type=int)
    prompt = (request.form.get("prompt") or "").strip()
    correct_answer = (request.form.get("correct_answer") or "").strip()

    if not section_id or not prompt:
        return jsonify({"error": "Bo'lim va masala matni majburiy"}), 400

    image_filename = None
    file = request.files.get("image")
    if file and file.filename:
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            return jsonify({"error": "Faqat PNG, JPG, JPEG, WEBP rasm yuklang"}), 400
        digest = hashlib.sha256(
            f"{datetime.utcnow().isoformat()}-{file.filename}".encode()
        ).hexdigest()[:16]
        image_filename = f"{digest}{ext}"
        file.save(os.path.join(UPLOAD_DIR, image_filename))

    conn = get_db()
    sec = conn.execute("SELECT id FROM sections WHERE id = ?", (section_id,)).fetchone()
    if not sec:
        conn.close()
        return jsonify({"error": "Bo'lim topilmadi"}), 404

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO questions (section_id, prompt, correct_answer, image_path, created_at) VALUES (?, ?, ?, ?, ?)",
        (section_id, prompt, correct_answer, image_filename, datetime.utcnow().isoformat()),
    )
    conn.commit()
    qid = cur.lastrowid
    conn.close()
    return jsonify({"id": qid, "ok": True}), 201


@app.post("/api/submissions")
def create_submission():
    data = request.get_json(silent=True) or {}
    student_name = (data.get("student_name") or "").strip()
    section_id = data.get("section_id")
    answers = data.get("answers") or {}

    if not student_name or not section_id:
        return jsonify({"error": "Ism Familiya va bo'lim tanlanishi shart"}), 400

    section_id = int(section_id)
    norm_name = normalize_name(student_name)

    conn = get_db()
    sec = conn.execute(
        "SELECT id, name, is_open FROM sections WHERE id = ?",
        (section_id,),
    ).fetchone()
    if not sec:
        conn.close()
        return jsonify({"error": "Bo'lim topilmadi"}), 404

    if not sec["is_open"]:
        conn.close()
        return jsonify({"error": f"'{sec['name']}' sinovi to'xtatilgan."}), 403

    dup = conn.execute(
        "SELECT id FROM submissions WHERE section_id = ? AND norm_name = ?",
        (section_id, norm_name),
    ).fetchone()
    if dup:
        conn.close()
        return jsonify({"error": "Bu o'quvchi ushbu bo'limda allaqachon javob yuborgan."}), 409

    q_rows = conn.execute(
        "SELECT id, prompt, correct_answer FROM questions WHERE section_id = ? ORDER BY id ASC",
        (section_id,),
    ).fetchall()

    items = []
    for q in q_rows:
        items.append(
            {
                "question_id": q["id"],
                "prompt": q["prompt"],
                "correct_answer": q["correct_answer"],
                "student_answer": str(answers.get(str(q["id"]), "")),
            }
        )

    score, comment = grade_with_gemini(sec["name"], items)

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO submissions (student_name, norm_name, section_id, score, comment, answers_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            student_name,
            norm_name,
            section_id,
            score,
            comment,
            json.dumps(answers, ensure_ascii=False),
            datetime.utcnow().isoformat(),
        ),
    )
    conn.commit()
    sub_id = cur.lastrowid
    conn.close()

    return jsonify(
        {
            "id": sub_id,
            "student_name": student_name,
            "section_name": sec["name"],
            "score": score,
            "comment": comment,
        }
    ), 201


@app.get("/api/submissions")
def list_submissions():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT s.id, s.student_name, sec.name AS section_name, s.score, s.comment, s.created_at
        FROM submissions s
        JOIN sections sec ON sec.id = s.section_id
        ORDER BY s.score DESC, s.id ASC
        """
    ).fetchall()
    conn.close()
    return jsonify(
        [
            {
                "id": r["id"],
                "student_name": r["student_name"],
                "section_name": r["section_name"],
                "score": r["score"],
                "comment": r["comment"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    )


@app.get("/api/report.pdf")
@require_admin
def report_pdf():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT s.student_name, sec.name AS section_name, s.score, s.comment
        FROM submissions s
        JOIN sections sec ON sec.id = s.section_id
        ORDER BY s.score DESC, s.id ASC
        """
    ).fetchall()
    conn.close()

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 50

    c.setFont("Helvetica-Bold", 15)
    c.drawString(40, y, "BilimSinov AI - Natijalar hisoboti")
    y -= 28

    c.setFont("Helvetica", 10)
    for idx, r in enumerate(rows, start=1):
        line = f"{idx}. {r['student_name']} | {r['section_name']} | Ball: {r['score']} | {r['comment'][:60]}"
        c.drawString(40, y, line)
        y -= 18
        if y < 50:
            c.showPage()
            y = height - 50
            c.setFont("Helvetica", 10)

    c.save()
    buf.seek(0)
    return send_file(
        buf,
        mimetype="application/pdf",
        as_attachment=True,
        download_name="bilimsinov-natijalar.pdf",
    )


INDEX_HTML = """<!DOCTYPE html>
<html lang="uz">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>BilimSinov AI</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #f4f6f9; margin: 0; color: #1f2937; }
    .wrap { max-width: 960px; margin: 28px auto; padding: 0 16px; }
    .card { background: #fff; border-radius: 12px; padding: 20px; margin-bottom: 16px; box-shadow: 0 1px 4px rgba(0,0,0,.06); }
    .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
    .space { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
    button { border: 0; border-radius: 8px; padding: 10px 14px; cursor: pointer; font-weight: 600; background: #2563eb; color: #fff; }
    button.secondary { background: #374151; }
    button.ghost { background: #e5e7eb; color: #111827; }
    input, select, textarea { border: 1px solid #d1d5db; border-radius: 8px; padding: 10px 12px; font-size: 14px; }
    input.grow, textarea.grow { flex: 1; min-width: 220px; }
    table { width: 100%; border-collapse: collapse; margin-top: 8px; }
    th, td { text-align: left; padding: 10px; border-bottom: 1px solid #e5e7eb; font-size: 14px; }
    .badge-open { color: #065f46; background: #d1fae5; padding: 2px 8px; border-radius: 999px; font-size: 12px; }
    .badge-closed { color: #991b1b; background: #fee2e2; padding: 2px 8px; border-radius: 999px; font-size: 12px; }
    .modal-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,.45); display: none; align-items: center; justify-content: center; z-index: 50; }
    .modal { background: #fff; border-radius: 12px; padding: 22px; width: 100%; max-width: 440px; box-shadow: 0 10px 30px rgba(0,0,0,.2); }
    .msg { margin-top: 10px; font-size: 14px; font-weight: 500; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="card space">
      <h2 style="margin:0;">BilimSinov AI</h2>
      <div class="row">
        <button class="secondary" onclick="switchMode('student')">O'quvchi</button>
        <button class="secondary" onclick="openAdminLogin()">Admin</button>
      </div>
    </div>

    <!-- O'quvchi paneli -->
    <div id="studentPanel">
      <div class="card">
        <div class="space">
          <div>Holat: <strong id="studentSectionStatus">Bo'lim tanlanmagan</strong></div>
          <select id="studentSectionSelect" onchange="onStudentSectionChange()"></select>
        </div>
        <div class="row" style="margin-top:12px;">
          <input id="studentName" class="grow" placeholder="Ism Familiya" />
        </div>
      </div>

      <div class="card" id="questionsBox">Bo'lim yuklanmoqda...</div>

      <div class="card">
        <button id="submitBtn" onclick="submitAnswers()">Javoblarni yuborish</button>
        <div id="studentMsg" class="msg"></div>
      </div>
    </div>

    <!-- Admin paneli -->
    <div id="adminPanel" style="display:none;">
      <div class="card row">
        <button onclick="openExamToggleModal()">Sinovni to'xtatish / boshlash</button>
        <button class="secondary" onclick="downloadPdf()">PDF (Chop etish)</button>
        <input id="newSectionName" class="grow" placeholder="Yangi bo'lim nomi" />
        <button onclick="addSection()">Bo'lim qo'shish</button>
      </div>

      <div class="card">
        <h3 style="margin-top:0;">Bo'limlar holati</h3>
        <div id="sectionsStatusList" class="row"></div>
      </div>

      <div class="card">
        <h3 style="margin-top:0;">Masalalar</h3>
        <div class="row">
          <select id="adminSectionSelect"></select>
          <input id="qPrompt" class="grow" placeholder="Masala matni" />
          <input id="qAnswer" placeholder="To'g'ri javob" />
        </div>
        <div class="row" style="margin-top:10px;">
          <input id="qImage" type="file" accept="image/*" />
          <button onclick="addQuestion()">Qo'shish</button>
        </div>
        <div id="adminMsg" class="msg"></div>
      </div>

      <div class="card">
        <h3 style="margin-top:0;">Natijalar (ball bo'yicha)</h3>
        <table>
          <thead>
            <tr><th>#</th><th>Ism Familiya</th><th>Bo'lim</th><th>Ball</th><th>Izoh</th></tr>
          </thead>
          <tbody id="resultsBody"></tbody>
        </table>
      </div>
    </div>
  </div>

  <!-- Qaysi sinovni to'xtatish / boshlash modali -->
  <div id="examToggleModal" class="modal-backdrop">
    <div class="modal">
      <h3 style="margin-top:0;">Qaysi sinovni to'xtatish yoki boshlash kerak?</h3>
      <select id="examToggleSelect" style="width:100%; margin-bottom:14px;"></select>
      <div class="row" style="justify-content:flex-end;">
        <button class="ghost" onclick="closeExamToggleModal()">Bekor qilish</button>
        <button onclick="confirmExamToggle()">Tasdiqlash</button>
      </div>
    </div>
  </div>

  <!-- Admin parol modali -->
  <div id="adminLoginModal" class="modal-backdrop">
    <div class="modal">
      <h3 style="margin-top:0;">Admin kirish</h3>
      <input id="adminPassInput" type="password" placeholder="Parol" style="width:100%; box-sizing:border-box; margin-bottom:12px;" />
      <div class="row" style="justify-content:flex-end;">
        <button class="ghost" onclick="closeAdminLogin()">Bekor qilish</button>
        <button onclick="submitAdminLogin()">Kirish</button>
      </div>
    </div>
  </div>

  <script>
    let sections = [];
    let currentQuestions = [];
    let adminToken = localStorage.getItem('bs_admin_token') || '';

    function switchMode(mode) {
      document.getElementById('studentPanel').style.display = mode === 'student' ? 'block' : 'none';
      document.getElementById('adminPanel').style.display = mode === 'admin' ? 'block' : 'none';
      if (mode === 'admin') {
        refreshAll().then(renderAdmin);
      } else {
        refreshAll().then(onStudentSectionChange);
      }
    }

    function openAdminLogin() {
      if (adminToken) {
        switchMode('admin');
        return;
      }
      document.getElementById('adminPassInput').value = '';
      document.getElementById('adminLoginModal').style.display = 'flex';
    }

    function closeAdminLogin() {
      document.getElementById('adminLoginModal').style.display = 'none';
    }

    async function submitAdminLogin() {
      const password = document.getElementById('adminPassInput').value;
      const res = await fetch('/api/admin/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password })
      });
      const data = await res.json();
      if (!res.ok) {
        alert(data.error || 'Kirishda xato');
        return;
      }
      adminToken = data.token;
      localStorage.setItem('bs_admin_token', adminToken);
      closeAdminLogin();
      switchMode('admin');
    }

    async function refreshAll() {
      const res = await fetch('/api/sections');
      sections = await res.json();

      const sSel = document.getElementById('studentSectionSelect');
      const aSel = document.getElementById('adminSectionSelect');
      const prevS = sSel.value;
      const prevA = aSel.value;

      sSel.innerHTML = sections.map(s => `<option value="${s.id}">${s.name}</option>`).join('');
      aSel.innerHTML = sections.map(s => `<option value="${s.id}">${s.name}</option>`).join('');

      if (prevS && sections.some(s => String(s.id) === String(prevS))) sSel.value = prevS;
      if (prevA && sections.some(s => String(s.id) === String(prevA))) aSel.value = prevA;
    }

    async function onStudentSectionChange() {
      const sSel = document.getElementById('studentSectionSelect');
      const box = document.getElementById('questionsBox');
      const statusEl = document.getElementById('studentSectionStatus');
      const submitBtn = document.getElementById('submitBtn');

      if (!sections.length) {
        statusEl.textContent = "Bo'lim yo'q";
        box.textContent = "Bo'lim yo'q.";
        submitBtn.disabled = true;
        return;
      }

      const secId = Number(sSel.value || sections[0].id);
      const sec = sections.find(s => s.id === secId) || sections[0];
      statusEl.innerHTML = sec.is_open
        ? `<span class="badge-open">Sinov ochiq</span>`
        : `<span class="badge-closed">Sinov to'xtatilgan</span>`;
      submitBtn.disabled = !sec.is_open;

      const res = await fetch(`/api/questions?section_id=${sec.id}`);
      currentQuestions = await res.json();

      if (!currentQuestions.length) {
        box.textContent = "Bu bo'limda hali masala yo'q.";
        return;
      }

      box.innerHTML = currentQuestions.map((q, idx) => `
        <div style="margin-bottom:16px;">
          <div><strong>${idx + 1}. ${escapeHtml(q.prompt)}</strong></div>
          ${q.image_url ? `<img src="${q.image_url}" style="max-width:320px; margin-top:8px; border-radius:8px;" />` : ''}
          <textarea class="grow ans-input" data-qid="${q.id}" rows="2" placeholder="Javobingizni yozing..." style="width:100%; box-sizing:border-box; margin-top:8px;" ${sec.is_open ? '' : 'disabled'}></textarea>
        </div>
      `).join('');
    }

    async function submitAnswers() {
      const name = document.getElementById('studentName').value.trim();
      const secId = Number(document.getElementById('studentSectionSelect').value);
      const msgEl = document.getElementById('studentMsg');

      const answers = {};
      document.querySelectorAll('.ans-input').forEach(el => {
        answers[el.dataset.qid] = el.value;
      });

      msgEl.textContent = "Yuborilmoqda va AI tekshirmoqda...";
      const res = await fetch('/api/submissions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ student_name: name, section_id: secId, answers })
      });
      const data = await res.json();
      if (!res.ok) {
        msgEl.textContent = data.error || "Xato yuz berdi";
        return;
      }
      msgEl.textContent = `Qabul qilindi! Ball: ${data.score} — ${data.comment}`;
    }

    async function renderAdmin() {
      const listEl = document.getElementById('sectionsStatusList');
      listEl.innerHTML = sections.map(s => `
        <div>
          <strong>${escapeHtml(s.name)}</strong>:
          <span class="${s.is_open ? 'badge-open' : 'badge-closed'}">${s.is_open ? 'Ochiq' : "To'xtatilgan"}</span>
        </div>
      `).join('');

      const rRes = await fetch('/api/submissions');
      const rows = await rRes.json();
      const body = document.getElementById('resultsBody');
      body.innerHTML = rows.map((r, i) => `
        <tr>
          <td>${i + 1}</td>
          <td>${escapeHtml(r.student_name)}</td>
          <td>${escapeHtml(r.section_name)}</td>
          <td>${r.score}</td>
          <td>${escapeHtml(r.comment)}</td>
        </tr>
      `).join('');
    }

    async function addSection() {
      const name = document.getElementById('newSectionName').value.trim();
      const msgEl = document.getElementById('adminMsg');
      if (!name) return;

      const res = await fetch('/api/sections', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Admin-Token': adminToken },
        body: JSON.stringify({ name })
      });
      const data = await res.json();
      if (!res.ok) {
        msgEl.textContent = data.error || 'Xato';
        return;
      }
      document.getElementById('newSectionName').value = '';
      msgEl.textContent = `Bo'lim qo'shildi: ${data.name} (Ochiq)`;
      await refreshAll();
      await renderAdmin();
    }

    async function addQuestion() {
      const secId = document.getElementById('adminSectionSelect').value;
      const prompt = document.getElementById('qPrompt').value.trim();
      const answer = document.getElementById('qAnswer').value.trim();
      const fileInput = document.getElementById('qImage');
      const msgEl = document.getElementById('adminMsg');

      const fd = new FormData();
      fd.append('section_id', secId);
      fd.append('prompt', prompt);
      fd.append('correct_answer', answer);
      if (fileInput.files[0]) fd.append('image', fileInput.files[0]);

      const res = await fetch('/api/questions', {
        method: 'POST',
        headers: { 'X-Admin-Token': adminToken },
        body: fd
      });
      const data = await res.json();
      if (!res.ok) {
        msgEl.textContent = data.error || 'Xato';
        return;
      }
      document.getElementById('qPrompt').value = '';
      document.getElementById('qAnswer').value = '';
      fileInput.value = '';
      msgEl.textContent = "Masala qo'shildi.";
    }

    function openExamToggleModal() {
      if (!sections.length) {
        alert("Avval bo'lim qo'shing.");
        return;
      }
      const sel = document.getElementById('examToggleSelect');
      sel.innerHTML = sections.map(s =>
        `<option value="${s.id}">${escapeHtml(s.name)} — ${s.is_open ? 'Ochiq (yopish)' : "To'xtatilgan (ochish)"}</option>`
      ).join('');
      document.getElementById('examToggleModal').style.display = 'flex';
    }

    function closeExamToggleModal() {
      document.getElementById('examToggleModal').style.display = 'none';
    }

    async function confirmExamToggle() {
      const sectionId = Number(document.getElementById('examToggleSelect').value);
      const res = await fetch('/api/sections/toggle', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Admin-Token': adminToken },
        body: JSON.stringify({ section_id: sectionId })
      });
      const data = await res.json();
      closeExamToggleModal();
      if (!res.ok) {
        alert(data.error || 'Xato');
        return;
      }
      document.getElementById('adminMsg').textContent =
        `"${data.name}" holati: ${data.is_open ? 'Ochiq' : "To'xtatilgan"}`;
      await refreshAll();
      await renderAdmin();
    }

    async function downloadPdf() {
      const res = await fetch('/api/report.pdf', {
        headers: { 'X-Admin-Token': adminToken }
      });
      if (!res.ok) {
        alert('PDF yuklashda xato');
        return;
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'bilimsinov-natijalar.pdf';
      a.click();
      URL.revokeObjectURL(url);
    }

    function escapeHtml(str) {
      return String(str || '').replace(/[&<>"']/g, m => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
      }[m]));
    }

    refreshAll().then(onStudentSectionChange);
  </script>
</body>
</html>
"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
