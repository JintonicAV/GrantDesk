"""GrantDesk — автономный учебный веб-стенд на Python и SQLite."""
import argparse
import csv
import io
import json
from contextlib import closing
from datetime import date, datetime, timedelta
from email import policy
from email.parser import BytesParser
from functools import partial
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

from dates import MOSCOW, moscow_time
from finance import FinanceError, FinanceRoutes, budget_editor, integer, parse_plan, plan_table
from grants import GrantRoutes, TRACKS, MODES, grant_fields

ROOT = Path(__file__).resolve().parent
STATUSES = {
    'submitted': 'В обработке', 'review': 'На проверке',
    'approved': 'Одобрено / В работе', 'rejected': 'Отклонено',
}
TRANSITIONS = {'submitted': ('review',), 'review': ('approved', 'rejected')}
ROLES = {'student': 'Студент', 'organizer': 'Координатор', 'expert': 'Эксперт'}
RUBRIC = (('impact', 'Польза для студентов', 40),
          ('feasibility', 'Реализуемость', 35), ('budget_score', 'Обоснованность бюджета', 25))
DEMO_PASSWORD = '1234'
MAX_PHOTO_BYTES = 5 * 1024 * 1024
REPORT_STATES = {'pending': 'На проверке', 'returned': 'На доработке', 'accepted': 'Принят'}
SEED_NAMES = {
    'student': ('Студент Демо', 'Студент ФИО'),
    'student2': ('Студент Резерв', 'Студент ФИО'),
    'organizer': ('Координатор демо-конкурса', 'Координатор ФИО'),
    'organizer2': ('Координатор другой программы', 'Координатор ФИО'),
    'expert': ('Эксперт комиссии 1', 'Эксперт № 1'),
    'expert2': ('Эксперт комиссии 2', 'Эксперт № 2'),
}
SEED_CONTEST_DESCRIPTIONS = {
    'Инициативы кампуса': 'Конкурс проектов по развитию кампуса. Укажите ожидаемый результат и сумму заявки.',
    'Результаты проектов': 'Конкурс студенческих инициатив. По итогам проекта участники представляют отчёт с фотографией.',
    'Социальные проекты кампуса': 'Конкурс инициатив, которые улучшают условия учёбы и жизнь в кампусе.',
    'Стартапы кампуса': 'Конкурс студенческих технологических проектов.',
    'Поездки на конференции': 'Поддержка студентов, которые представляют свои работы на конференциях.',
    'Фестиваль полезных идей': 'Приём заявок на проведение открытых мастерских и встреч в кампусе.',
}
SEED_PROJECT_SUMMARIES = {
    'Обмен учебными материалами': 'Организуем обмен конспектами и учебниками между студентами старших и младших курсов.',
    'Лаборатория студенческих инициатив': 'Подготовим помещение и материалы для открытых занятий и встреч студенческих команд.',
    'Поездка на конференцию': 'Представлю результаты исследования на студенческой конференции.',
    'День открытых мастерских': 'Проведём открытые занятия в мастерских для студентов младших курсов.',
}


def today():
    return datetime.now(MOSCOW).date()


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    return db


def digest(password, salt):
    return pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 250_000).hex()


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.execute('PRAGMA journal_mode = WAL')
        db.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8'))
        migrate_roles(db)
        migrate_budget_limits(db)
        db.execute('BEGIN IMMEDIATE')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(contest_review)')}
        if 'evaluation' not in columns:
            db.execute("ALTER TABLE contest_review ADD COLUMN evaluation TEXT NOT NULL DEFAULT 'expert' "
                       "CHECK(evaluation IN ('expert','direct'))")
        if not any(row['name'] == 'updated_at' for row in db.execute('PRAGMA table_info(contests)')):
            db.execute('ALTER TABLE contests ADD COLUMN updated_at TEXT')
        if not any(row['name'] == 'reviewed_at' for row in db.execute('PRAGMA table_info(budget_changes)')):
            db.execute('ALTER TABLE budget_changes ADD COLUMN reviewed_at TEXT')
            backfill_application_activity(db)
        if db.execute('SELECT 1 FROM users LIMIT 1').fetchone():
            add_experts(db)
            refresh_seed_labels(db)
            if db.execute("INSERT OR IGNORE INTO app_settings VALUES ('demo-password-1234')").rowcount:
                for account in db.execute('SELECT id FROM users').fetchall():
                    salt = secrets.token_hex(16)
                    db.execute('UPDATE users SET salt=?,password_hash=? WHERE id=?',
                               (salt, digest(DEMO_PASSWORD, salt), account['id']))
            return
        accounts = (
            ('organizer', 'organizer'),
            ('student', 'student'),
            ('student2', 'student'),
            ('organizer2', 'organizer'),
        )
        for login, role in accounts:
            salt = secrets.token_hex(16)
            db.execute('INSERT INTO users (login,name,role,salt,password_hash) VALUES (?,?,?,?,?)',
                       (login, SEED_NAMES[login][1], role, salt, digest(DEMO_PASSWORD, salt)))
        contest = db.execute(
            'INSERT INTO contests (organizer_id,title,description,deadline,budget) VALUES (1,?,?,?,?)',
            ('Инициативы кампуса',
             SEED_CONTEST_DESCRIPTIONS['Инициативы кампуса'],
             (today() + timedelta(days=30)).isoformat(), 100000)).lastrowid
        entry = db.execute(
            'INSERT INTO applications (contest_id,student_id,title,summary,amount,status,comment) '
            'VALUES (?,2,?,?,?,?,?)',
            (contest, 'Обмен учебниками', 'Организуем открытую полку обмена учебной литературой.',
             18000, 'approved', 'Подходит для тестового запуска в библиотеке.')).lastrowid
        db.executemany('INSERT INTO status_events (application_id,actor_id,status,comment) VALUES (?,?,?,?)',
                       [(entry, 2, 'submitted', ''), (entry, 1, 'review', ''),
                        (entry, 1, 'approved', 'Подходит для тестового запуска в библиотеке.')])

        add_experts(db)
        db.execute("INSERT INTO app_settings VALUES ('demo-password-1234')")


def backfill_application_activity(db):
    db.execute("""
        UPDATE applications SET updated_at=MAX(updated_at, COALESCE((
            SELECT MAX(moment) FROM (
                SELECT MAX(happened_at) AS moment FROM status_events WHERE application_id=applications.id
                UNION ALL SELECT MAX(submitted_at) FROM expert_reviews WHERE application_id=applications.id
                UNION ALL SELECT MAX(MAX(submitted_at,COALESCE(reviewed_at,'')))
                    FROM project_reports WHERE application_id=applications.id
                UNION ALL SELECT MAX(MAX(submitted_at,COALESCE(reviewed_at,'')))
                    FROM budget_versions WHERE application_id=applications.id
                UNION ALL SELECT MAX(created_at) FROM budget_changes WHERE application_id=applications.id
                UNION ALL SELECT MAX(r.submitted_at) FROM expense_receipts r
                    JOIN budget_items i ON i.id=r.item_id JOIN budget_versions v ON v.id=i.version_id
                    WHERE v.application_id=applications.id
                UNION ALL SELECT MAX(MAX(COALESCE(submitted_at,''),COALESCE(accepted_at,'')))
                    FROM milestones WHERE application_id=applications.id
            )
        ),''))
    """)


def add_experts(db):
    for login in ('expert', 'expert2'):
        if not db.execute('SELECT 1 FROM users WHERE login=?', (login,)).fetchone():
            salt = secrets.token_hex(16)
            db.execute("INSERT INTO users (login,name,role,salt,password_hash) VALUES (?,?,'expert',?,?)",
                       (login, SEED_NAMES[login][1], salt, digest(DEMO_PASSWORD, salt)))


def refresh_seed_labels(db):
    db.executemany('UPDATE users SET name=? WHERE login=? AND name=?',
                   [(current, login, old) for login, (old, current) in SEED_NAMES.items()])
    old_descriptions = {
        'Инициативы кампуса': 'Учебный конкурс для идей, которые улучшают жизнь в кампусе. Опишите результат и запрашиваемую сумму.',
        'Результаты проектов': 'Учебный конкурс для показа итоговой отчётности. Фото прикрепляет студент.',
    }
    db.executemany('UPDATE contests SET description=? WHERE title=? AND description=? '
                   "AND organizer_id=(SELECT id FROM users WHERE login='organizer')",
                   [(text, title, old_descriptions.get(title, 'Учебный конкурс для показа настроек, оценки заявок и работы с результатами.'))
                    for title, text in SEED_CONTEST_DESCRIPTIONS.items()])
    db.executemany('UPDATE applications SET summary=? WHERE title=? AND summary=? '
                   "AND student_id=(SELECT id FROM users WHERE login='student')",
                   [(text, title, 'Учебная заявка с вымышленными данными.') for title, text in SEED_PROJECT_SUMMARIES.items()])


def migrate_roles(db):
    definition = db.execute("SELECT sql FROM sqlite_master WHERE name='users'").fetchone()[0]
    if "'expert'" in definition:
        return
    db.execute('PRAGMA foreign_keys=OFF')
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            definition = db.execute("SELECT sql FROM sqlite_master WHERE name='users'").fetchone()[0]
            if "'expert'" in definition:
                return
            updated = definition.replace('CREATE TABLE users', 'CREATE TABLE new_users')
            updated = updated.replace("'organizer', 'student'", "'organizer', 'student', 'expert'")
            db.execute(updated)
            db.execute('INSERT INTO new_users SELECT * FROM users')
            db.execute('DROP TABLE users')
            db.execute('ALTER TABLE new_users RENAME TO users')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise RuntimeError('Нарушена целостность базы при обновлении.')
    finally:
        db.execute('PRAGMA foreign_keys=ON')


def migrate_budget_limits(db):
    definitions = [('applications', 'CHECK (amount > 0)', 'CHECK (amount >= 0)'),
                   ('contests', 'CHECK (budget > 0)', 'CHECK (budget >= 0)'),
                   ('contest_review', 'CHECK(total_budget > 0)', 'CHECK(total_budget >= 0)')]
    db.execute('PRAGMA foreign_keys=OFF')
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            for table, before, after in definitions:
                sql = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
                if before not in sql:
                    continue
                new = f'{table}_replacement'
                ddl = re.sub(r'^CREATE TABLE\s+\S+', f'CREATE TABLE {new}', sql, count=1)
                db.execute(ddl.replace(before, after))
                db.execute(f'INSERT INTO {new} SELECT * FROM {table}')
                db.execute(f'DROP TABLE {table}')
                db.execute(f'ALTER TABLE {new} RENAME TO {table}')
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise RuntimeError('Нарушена целостность базы при обновлении бюджета.')
    finally:
        db.execute('PRAGMA foreign_keys=ON')


class PageError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def esc(value):
    return escape(str(value), quote=True)


def money(amount):
    return f'{amount:,}'.replace(',', ' ') + ' ₽'


def local_date(value):
    return date.fromisoformat(value).strftime('%d.%m.%Y')


def pill(status):
    return f'<span class="pill {status}">{STATUSES[status]}</span>'


def field(values, key, label, low, high):
    value = values.get(key, '').strip()
    if not low <= len(value) <= high:
        raise PageError(422, f'Поле «{label}» должно содержать от {low} до {high} символов.')
    return value


def positive(values, key, label, maximum):
    value = values.get(key, '').strip()
    if not re.fullmatch(r'[0-9]{1,9}', value) or not 1 <= int(value) <= maximum:
        raise PageError(422, f'Поле «{label}» должно содержать целое число от 1 до {money(maximum)}.')
    return int(value)


def photo_format(data):
    if (data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9') and len(data) > 20):
        return 'image/jpeg'
    if (data.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR')
            and data.endswith(b'\x00\x00\x00\x00IEND\xaeB`\x82') and len(data) > 44):
        return 'image/png'
    raise PageError(422, 'Выберите фотографию в формате JPG или PNG.')


class Handler(GrantRoutes, FinanceRoutes, BaseHTTPRequestHandler):
    today_date = staticmethod(today)
    image_kind = staticmethod(photo_format)

    def __init__(self, *args, db_path, **kwargs):
        self.db_path = db_path
        super().__init__(*args, **kwargs)

    def do_GET(self):
        self.dispatch('GET')

    def do_POST(self):
        self.dispatch('POST')

    def dispatch(self, method):
        self.user = None
        self.temp = None
        self.url = urlsplit(self.path)
        try:
            self.cookies = SimpleCookie(self.headers.get('Cookie', ''))
        except CookieError:
            self.cookies = SimpleCookie()
        try:
            with closing(connect(self.db_path)) as db, db:
                self.db = db
                self.user = self.current_user()
                if method == 'GET':
                    self.get_page()
                else:
                    self.post_page()
        except (PageError, FinanceError) as exc:
            self.page(HTTPStatus(exc.status).phrase,
                      f'<section class="panel error"><h1>{esc(exc)}</h1>'
                      '<a class="button" href="/">Вернуться в кабинет</a></section>', exc.status)
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc):
                raise
            self.page('Хранилище занято', '<h1>Повторите действие через несколько секунд</h1>', 503)

    def current_user(self):
        token = self.cookie('grant_session')
        return self.db.execute(
            'SELECT users.*, sessions.csrf FROM sessions JOIN users ON users.id=sessions.user_id '
            'WHERE token=? AND expires>?', (token, int(time.time()))).fetchone()

    def cookie(self, name):
        return self.cookies[name].value if name in self.cookies else ''

    def response(self, status, payload=b'', kind='text/html; charset=utf-8', headers=()):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy',
                         "default-src 'none'; style-src 'self'; img-src 'self'; script-src 'self';"
                         "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def redirect(self, path, cookie=None):
        headers = [('Location', path)]
        if cookie:
            headers.append(('Set-Cookie', cookie))
        self.response(303, headers=headers)

    def csrf(self, token=None):
        return f'<input type="hidden" name="csrf" value="{esc(token or self.user["csrf"])}">'

    def require_role(self, role=None):
        if not self.user:
            raise PageError(401, 'Войдите в свой кабинет.')
        if role and self.user['role'] != role:
            raise PageError(403, 'У вашей роли нет доступа к этому действию.')

    def page(self, title, body, status=200, headers=()):
        user = self.user
        side = ''
        if user:
            is_student = user['role'] == 'student'
            label = 'Все конкурсы' if is_student else 'Мои конкурсы'
            links = [('/', label), ('/my', 'Мои заявки')] if is_student else [('/', label), ('/queue', 'Заявки'), ('/reports', 'Отчёты проектов'), ('/contests/summary', 'Сводка конкурсов')]
            if user['role'] == 'expert':
                links = [('/', 'Назначенные заявки')]
            nav = ''.join(
                f'<a class="nav {"active" if self.url.path == href else ""}" href="{href}">{text}</a>'
                for href, text in links
            )
            side = f'''<aside><div class="brand"><i>G</i><div>GrantDesk<small>Студенческие гранты</small></div></div>
              <nav aria-label="Навигация">{nav}</nav>
              <div class="profile"><small>{ROLES[user['role']]}</small><strong>{esc(user['name'])}</strong>
                <form method="post" action="/logout">{self.csrf()}<button class="link">Выйти</button></form></div></aside>'''
        notice = {
            'published': 'Конкурс опубликован.', 'submitted': 'Заявка отправлена.',
             'saved': 'Статус заявки обновлён.',
            'assigned': 'Эксперт назначен.',
            'scored': 'Оценка сохранена.',
            'sheet_saved': 'Оценочный лист сохранён.',
            'winners_saved': 'Победители утверждены.',
            'draft_saved': 'Черновик сохранён.',
            'budget_updated': 'Исправленная смета отправлена.',
            'budget_returned': 'Смета возвращена на доработку.',
            'receipt_sent': 'Документ отправлен на проверку.',
            'receipt_checked': 'Решение по документу сохранено.',
            'report_sent': 'Отчёт отправлен координатору.',
            'report_saved': 'Решение по отчёту сохранено.', 
        }.get(parse_qs(self.url.query).get('notice', [''])[0])
        flash = f'<p class="notice" role="status">{notice}</p>' if notice else ''
        doc = f'''<!doctype html><html lang="ru"><head><meta charset="utf-8">
          <meta name="viewport" content="width=device-width, initial-scale=1">
          <title>{esc(title)} — GrantDesk</title><link rel="stylesheet" href="/static/style.css"><script src="/static/budget.js" defer></script>
          </head><body class="{'workspace' if user else 'guest'}">{side}<main>
          {flash}{body}</main></body></html>'''
        self.response(status, doc.encode(), headers=headers)

    def get_page(self):
        path = self.url.path
        if path == '/static/style.css':
            return self.response(200, (ROOT / 'static/style.css').read_bytes(), 'text/css; charset=utf-8')
        if path == '/static/budget.js':
            return self.response(200, (ROOT / 'static/budget.js').read_bytes(), 'text/javascript; charset=utf-8')
        if path == '/login' or path == '/' and not self.user:
            return self.login()
        self.require_role()
        if path == '/':
            if self.user['role'] == 'expert':
                return self.expert_queue()
            return self.dashboard()
        match = re.fullmatch(r'/contests/([0-9]{1,12})/ranking(?:/(csv))?', path)
        if match:
            return self.ranking(int(match[1]), bool(match[2]))
        match = re.fullmatch(r'/reviews/([0-9]{1,12})', path)
        if match:
            return self.expert_card(int(match[1]))
        if path == '/contests/summary':
            return self.contest_summary()
        if path == '/contests/new':
            self.require_role('organizer')
            return self.new_contest()
        reuse = re.fullmatch(r'/contests/([0-9]{1,12})/(reuse|edit)', path)
        if reuse:
            self.require_role('organizer')
            source = self.load_contest(int(reuse[1]))
            if source['organizer_id'] != self.user['id']:
                raise PageError(404, 'Конкурс не найден в вашем кабинете.')
            return self.new_contest(source, edit=reuse[2] == "edit")
        if path == '/my':
            self.require_role('student')
            return self.entry_list()
        if path == '/reports':
            return self.reports_queue()
        report_route = re.fullmatch(r'/applications/([0-9]{1,12})/report(?:/photo/([0-9]{1,12}))?', path)
        if report_route:
            key = int(report_route[1])
            return self.report_photo(key, int(report_route[2])) if report_route[2] else self.report_card(key)
        distribution = re.fullmatch(r'/contests/([0-9]{1,12})/distribution', path)
        if distribution:
            return self.competition_ranking(int(distribution[1]))
        certificate = re.fullmatch(r'/applications/([0-9]{1,12})/certificate', path)
        if certificate:
            return self.certificate(int(certificate[1]))
        finance_route = re.fullmatch(r'/applications/([0-9]{1,12})/finance(?:/(pdf|print|receipt/([0-9]{1,12})))?', path)
        if finance_route:
            key = int(finance_route[1])
            if finance_route[3]:
                return self.get_receipt(key, int(finance_route[3]))
            if finance_route[2]:
                return self.budget_document(key, finance_route[2] == 'pdf')
            return self.finance_card(key)
        if path == '/queue':
            self.require_role('organizer')
            return self.entry_list()
        match = re.fullmatch(r'/contests/([0-9]{1,12})', path)
        if match:
            return self.contest(int(match[1]))
        match = re.fullmatch(r'/applications/([0-9]{1,12})', path)
        if match:
            return self.application(int(match[1]))
        raise PageError(404, 'Страница не найдена.')

    def form(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            raise PageError(400, 'Не удалось прочитать форму.')
        if not 0 < length <= 128000:
            raise PageError(413, 'Слишком большой или пустой запрос.')
        if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
            raise PageError(415, 'Ожидается обычная HTML-форма.')
        try:
            fields = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True, max_num_fields=16)
        except ValueError:
            raise PageError(400, 'Не удалось прочитать форму.')
        return {key: values[-1] for key, values in fields.items()}

    def verify_csrf(self, values):
        if not compare_digest(values.get('csrf', '').encode(), self.user['csrf'].encode()):
            raise PageError(403, 'Защита формы: обновите страницу и повторите действие.')

    def post_page(self):
        path = self.url.path
        report_route = re.fullmatch(r'/applications/([0-9]{1,12})/report', path)
        if report_route:
            return self.submit_report(int(report_route[1]))
        spending = re.fullmatch(r'/applications/([0-9]{1,12})/finance/spending', path)
        if spending:
            return self.submit_spending(int(spending[1]))
        values = self.form()
        if path == '/login':
            return self.sign_in(values)
        self.require_role()
        self.verify_csrf(values)
        report_decision = re.fullmatch(r'/applications/([0-9]{1,12})/report/decision', path)
        if report_decision:
            return self.decide_report(int(report_decision[1]), values)
        finance_action = re.fullmatch(r'/applications/([0-9]{1,12})/finance/(revise|return|milestone)', path)
        if finance_action:
            action = {'revise': self.revise_budget, 'return': self.return_budget, 'milestone': self.add_milestone}
            return action[finance_action[2]](int(finance_action[1]), values)
        receipt = re.fullmatch(r'/applications/([0-9]{1,12})/finance/receipt/([0-9]{1,12})/check', path)
        if receipt:
            return self.check_receipt(int(receipt[1]), int(receipt[2]), values)
        milestone = re.fullmatch(r'/applications/([0-9]{1,12})/finance/milestone/([0-9]{1,12})/(submit|accept)', path)
        if milestone:
            return self.update_milestone(int(milestone[1]), int(milestone[2]), milestone[3], values)
        distribution = re.fullmatch(r'/contests/([0-9]{1,12})/distribution', path)
        if distribution:
            return self.competition_ranking(int(distribution[1]), apply=True, transport=values)
        edit = re.fullmatch(r'/contests/([0-9]{1,12})/edit', path)
        if edit:
            self.require_role('organizer')
            return self.publish(values, edit_id=int(edit[1]))
        scores = re.fullmatch(r'/applications/([0-9]{1,12})/scores', path)
        if scores:
            return self.save_coordinator_scores(int(scores[1]), values)
        change = re.fullmatch(r'/applications/([0-9]{1,12})/finance/change(/decision)?', path)
        if change:
            action = self.decide_budget_change if change[2] else self.request_budget_change
            return action(int(change[1]), values)
        if path == '/logout':
            self.db.execute('DELETE FROM sessions WHERE token=?', (self.cookie('grant_session'),))
            self.db.commit()
            return self.redirect('/login', 'grant_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax')
        if path == '/contests/new':
            self.require_role('organizer')
            return self.publish(values)
        match = re.fullmatch(r'/contests/([0-9]{1,12})/apply', path)
        if match:
            self.require_role('student')
            if values.get('intent') == 'draft':
                return self.save_draft(int(match[1]), values)
            return self.submit(int(match[1]), values)
        match = re.fullmatch(r'/applications/([0-9]{1,12})/decision', path)
        if match:
            self.require_role('organizer')
            return self.decide(int(match[1]), values)
        match = re.fullmatch(r'/applications/([0-9]{1,12})/assign', path)
        if match:
            return self.assign(int(match[1]), values)
        match = re.fullmatch(r'/reviews/([0-9]{1,12})', path)
        if match:
            return self.score(int(match[1]), values)
        raise PageError(404, 'Действие не найдено.')

    def login(self, message='', status=200):
        token = secrets.token_urlsafe(24)
        warning = f'<p class="notice error" role="alert">{esc(message)}</p>' if message else ''
        self.page('Вход',
                  f'''<section class="auth"><div class="brand"><i>G</i>GrantDesk</div>
                  <h1>Вход в кабинет</h1><p>Платформа студенческих грантов.</p>
                  {warning}<form method="post" action="/login" class="form">{self.csrf(token)}
                  <label>Логин<input name="login" required maxlength="40" autocomplete="username"></label>
                  <label>Пароль<input type="password" name="password" required maxlength="100" autocomplete="current-password"></label>
                  <button class="button">Войти</button></form>
                  <p class="hint">Учебные аккаунты: <code>organizer</code>, <code>expert</code>, <code>expert2</code>, <code>student</code>, <code>student2</code><br>
                  Пароль: <code>{DEMO_PASSWORD}</code></p></section>''',
                  status, [('Set-Cookie', f'grant_login={token}; Path=/; Max-Age=900; HttpOnly; SameSite=Lax')])

    def sign_in(self, values):
        token = self.cookie('grant_login')
        if not token or not compare_digest(token.encode(), values.get('csrf', '').encode()):
            raise PageError(403, 'Откройте страницу входа заново.')
        account = self.db.execute('SELECT * FROM users WHERE login=?', (values.get('login', ''),)).fetchone()
        password = values.get('password', '')
        if not account or len(password) > 100 or not compare_digest(
                account['password_hash'], digest(password, account['salt'])):
            return self.login('Проверьте логин и пароль.', 401)
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        self.db.execute('DELETE FROM sessions WHERE expires<=? OR token=?', (now, self.cookie('grant_session')))
        self.db.execute('INSERT INTO sessions VALUES (?,?,?,?)',
                        (token, account['id'], secrets.token_urlsafe(24), now + 28800))
        self.db.commit()
        self.redirect('/', f'grant_session={token}; Path=/; Max-Age=28800; HttpOnly; SameSite=Lax')

    def dashboard(self):
        organizer = self.user['role'] == 'organizer'
        if organizer:
            contests = self.db.execute(
                'SELECT contests.*, COUNT(a.id) AS count FROM contests '
                'LEFT JOIN applications a ON a.contest_id=contests.id '
                'WHERE organizer_id=? GROUP BY contests.id ORDER BY contests.id DESC', (self.user['id'],)).fetchall()
            count = sum(row['count'] for row in contests)
            pending = self.db.execute(
                "SELECT COUNT(*) FROM applications a JOIN contests c ON c.id=a.contest_id "
                "WHERE c.organizer_id=? AND a.status IN ('submitted','review')", (self.user['id'],)).fetchone()[0]
            button = '<a class="button" href="/contests/new">＋ Опубликовать конкурс</a>'
            metrics = [(len(contests), 'Конкурсы'), (count, 'Заявки'), (pending, 'Ожидают решения')]
            heading = 'Мои конкурсы'
            subtitle = 'Публикуйте конкурсы и следите за заявками в одном кабинете.'
        else:
            contests = self.db.execute(
                'SELECT * FROM contests WHERE deadline>=? ORDER BY id DESC', (today().isoformat(),)).fetchall()
            count = self.db.execute('SELECT COUNT(*) FROM applications WHERE student_id=?', (self.user['id'],)).fetchone()[0]
            button = '<a class="button secondary" href="/my">Мои заявки →</a>'
            metrics = [(len(contests), 'Открытые конкурсы'), (count, 'Мои заявки')]
            heading = 'Каталог конкурсов'
            subtitle = 'Выберите конкурс, расскажите о проекте и следите за решением.'
        cards = []
        for contest in contests:
            opened = contest['deadline'] >= today().isoformat()
            state = 'Приём заявок' if opened else 'Приём завершён'
            cards.append(f'''<article class="card"><span class="pill {'approved' if opened else 'closed'}">{state}</span>
            <h3><a href="/contests/{contest['id']}">{esc(contest['title'])}</a></h3>
            <p>{esc(contest['description'])}</p><div class="cardfoot"><span>До {local_date(contest['deadline'])}</span>
            <strong>{'до ' + money(contest['budget']) if contest['budget'] else 'Без сметы'}</strong></div></article>''')
        numbers = ''.join(f'<div class="stat"><strong>{value}</strong><small>{label}</small></div>' for value, label in metrics)
        content = ''.join(cards) or '<p class="empty">Конкурсов для показа пока нет.</p>'
        self.page(heading, f'''<header class="heading"><div><h1>{heading}</h1><p>{subtitle}</p></div>{button}</header>
                  <section class="stats" aria-label="Сводка">{numbers}</section>
                  <h2>{'Опубликованные конкурсы' if organizer else 'Доступные конкурсы'}</h2><section class="cards">{content}</section>''')

    def contest_summary(self):
        self.require_role('organizer')
        rows = self.db.execute("""
            SELECT c.id,c.title,settings.total_budget,settings.evaluation,
                   COUNT(a.id) AS applications,
                   COUNT(CASE WHEN a.status='approved' THEN 1 END) AS approved,
                   COALESCE(SUM(CASE WHEN a.status='approved' THEN a.amount END),0) AS allocated,
                   COUNT(CASE WHEN a.status='approved' AND report.state='accepted' THEN 1 END) AS closed
            FROM contests c
            LEFT JOIN contest_review settings ON c.id=settings.contest_id
            LEFT JOIN applications a ON a.contest_id=c.id
            LEFT JOIN project_reports report ON report.id=(
                SELECT MAX(previous.id) FROM project_reports previous WHERE previous.application_id=a.id)
            WHERE c.organizer_id=?
            GROUP BY c.id ORDER BY c.id DESC
        """, (self.user['id'],)).fetchall()
        body = ''
        for row in rows:
            mode = 'С экспертами' if row['evaluation'] == 'expert' else 'Решение координатора'
            total = '—' if row['total_budget'] is None else money(row['total_budget'])
            body += (f'<tr><td><a href="/contests/{row["id"]}">{esc(row["title"])}</a></td><td>{mode}</td>'
                     f'<td>{row["applications"]}</td><td>{money(row["allocated"])} / {total}</td>'
                     f'<td>{row["closed"]} из {row["approved"]}</td>'
                     f'<td><a href="/contests/{row["id"]}/reuse">Повторить конкурс</a></td></tr>')
        self.page('Сводка конкурсов', '<h1>Сводка конкурсов</h1>'
                  '<p>Заявки и принятые отчёты по всем вашим конкурсам.</p>'
                  '<div class="table-wrap"><table><thead><tr><th>Конкурс</th><th>Формат</th><th>Заявки</th>'
                  '<th>Одобрено / бюджет</th><th>Отчёты приняты</th><th>Запуск</th></tr></thead>'
                  f'<tbody>{body or "<tr><td colspan=6>Конкурсов пока нет.</td></tr>"}</tbody></table></div>')

    def new_contest(self, source=None, edit=False):
        if edit and self.db.execute('SELECT 1 FROM applications WHERE contest_id=? LIMIT 1', (source['id'],)).fetchone():
            raise PageError(409, 'Настройки зафиксированы после первой заявки. Для нового регламента повторите конкурс.')
        title = source['title'] if source else ''
        description = source['description'] if source else ''
        budget = source['budget'] if source else 80000
        settings = self.contest_settings(source['id']) if source else None
        total = settings['total_budget'] if settings else budget
        expert = settings['evaluation'] == 'expert' if settings else source is None
        expenses = bool(source and self.reporting_requires_expenses(source['id']))
        policy_limit = self.finance_policy(source['id']) if source else None
        profile = self.grant_profile(source['id']) if source else None
        controls = grant_fields(profile, self.criteria(source['id']) if source else ())
        heading = 'Редактировать конкурс' if edit else 'Повторный запуск' if source else 'Новый конкурс'
        target = f'/contests/{source["id"]}/edit' if edit else '/contests/new'
        deadline = source['deadline'] if edit else today() + timedelta(days=14)
        detail = ('Настройки заполнены по предыдущему конкурсу. Проверьте название, новый срок и суммы перед публикацией.'
                  if source else 'Выберите порядок рассмотрения заявок и задайте бюджет.')
        self.page(heading, f'''<a class="back" href="/">← Мои конкурсы</a><h1>{heading}</h1>
          <p>{detail}</p><section class="panel">
          <form method="post" action="{target}" class="form" data-finance-policy>{self.csrf()}{controls}
          <label>Название конкурса<input name="title" minlength="4" maxlength="100" value="{esc(title)}" required></label>
          <label>Описание конкурса<textarea name="description" rows="3" minlength="12" maxlength="1000" required>{esc(description)}</textarea></label>
          <div class="formrow"><label>Срок приёма заявок (МСК)<input type="date" name="deadline" min="{today()}" value="{deadline}" required></label>
          <label data-amount-policy>Лимит на заявку, ₽<input type="number" name="budget" min="1" max="10000000" value="{budget}" required></label></div>
          <label data-amount-policy>Общий бюджет конкурса, ₽<input type="number" name="total_budget" min="1" max="100000000" value="{total}" required></label>
          <label class="checkbox" data-legacy-expenses><input type="checkbox" name="expenses_required" value="1" {"checked" if expenses else ""}> Требовать фактические расходы в итоговом отчёте</label>
          <label data-labor-policy>Лимит на оплату труда (%)<input type="number" name="labor_limit" min="0" max="100" step="1" value="{policy_limit if policy_limit is not None else 30}" required>
          <small data-labor-hint hidden>В социальных проектах оплата труда команды запрещена</small></label>
          <label>Формат рассмотрения<select name="evaluation" required>
          <option value="direct" {"selected" if not expert else ""}>Решение координатора</option>
          <option value="expert" {"selected" if expert else ""}>Оценки двух экспертов</option>
          </select></label>
          <p>В первом формате координатор рассматривает и решает. Во втором он назначает двух экспертов, затем утверждает решение с учётом рейтинга. Бюджет проверяется в обоих форматах.</p>
          <div><button class="button">Опубликовать конкурс</button></div></form></section>''')

    def publish(self, values, edit_id=None):
        title = field(values, 'title', 'Название конкурса', 4, 100)
        description = field(values, 'description', 'Описание конкурса', 12, 1000)
        raw_date = values.get('deadline', '')
        try:
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', raw_date):
                raise ValueError()
            deadline = date.fromisoformat(raw_date)
        except ValueError:
            raise PageError(422, 'Укажите дату окончания приёма заявок.')
        if not today() <= deadline <= today() + timedelta(days=730):
            raise PageError(422, 'Укажите дату от сегодняшнего дня до двух лет вперёд.')
        grant = self.grant_settings_from_form(values) if 'track' in values or 'finance_mode' in values else None
        no_budget = bool(grant and grant[1] == 'none')
        budget = 0 if no_budget else positive(values, 'budget', 'Лимит на заявку', 10000000)
        total = None
        evaluation = values.get('evaluation', 'expert')
        if evaluation not in ('direct', 'expert'):
            raise PageError(422, 'Выберите формат рассмотрения.')
        if grant or 'total_budget' in values or 'evaluation' in values:
            total = 0 if no_budget else positive(values, 'total_budget', 'Общий бюджет', 100000000)
            if total < budget:
                raise PageError(422, 'Общий бюджет должен покрывать лимит одной заявки.')
        self.db.execute('BEGIN IMMEDIATE')
        if edit_id is not None:
            current = self.load_contest(edit_id)
            if current['organizer_id'] != self.user['id']:
                raise PageError(404, 'Конкурс не найден.')
            if self.db.execute('SELECT 1 FROM applications WHERE contest_id=? LIMIT 1', (edit_id,)).fetchone():
                raise PageError(409, 'Настройки зафиксированы после первой заявки.')
            self.db.execute("UPDATE contests SET title=?,description=?,deadline=?,budget=?,"
                            "updated_at=strftime('%Y-%m-%d %H:%M:%f','now') WHERE id=?",
                            (title,description,deadline.isoformat(),budget,edit_id))
            key = edit_id
        else:
            key = self.db.execute("INSERT INTO contests (organizer_id,title,description,deadline,budget,updated_at) "
                                  "VALUES (?,?,?,?,?,strftime('%Y-%m-%d %H:%M:%f','now'))",
                                  (self.user['id'],title,description,deadline.isoformat(),budget)).lastrowid
        if grant:
            self.store_grant_profile(key, *grant)
        elif values.get('require_budget') == '1':
            labor_limit = integer(values.get('labor_limit'), 'Лимит оплаты труда', 100, 0)
            self.db.execute('INSERT INTO finance_policy VALUES (?,?)', (key,labor_limit))
        if total is not None:
            self.db.execute('INSERT INTO contest_review (contest_id,total_budget,evaluation) VALUES (?,?,?) '
                            'ON CONFLICT(contest_id) DO UPDATE SET total_budget=excluded.total_budget,evaluation=excluded.evaluation',
                            (key,total,evaluation))
        self.db.execute('DELETE FROM contest_reporting WHERE contest_id=?', (key,))
        if not no_budget and values.get('expenses_required') == '1':
            self.db.execute('INSERT INTO contest_reporting VALUES (?,1) ON CONFLICT(contest_id) DO NOTHING', (key,))
        self.db.commit()
        self.redirect(f'/contests/{key}?notice=published')

    def load_contest(self, key):
        row = self.db.execute('SELECT * FROM contests WHERE id=?', (key,)).fetchone()
        if not row:
            raise PageError(404, 'Конкурс не найден.')
        return row

    def contest(self, key):
        row = self.load_contest(key)
        is_student = self.user['role'] == 'student'
        if not is_student and (self.user['role'] != 'organizer' or row['organizer_id'] != self.user['id']):
            raise PageError(404, 'Конкурс не найден в вашем кабинете.')
        opened = row['deadline'] >= today().isoformat()
        content = self.list_table('a.contest_id=?', key) if not is_student else ''
        settings = self.contest_settings(key)
        expert = self.uses_experts(settings)
        profile = self.grant_profile(key)
        criteria = self.criteria_block(key)
        mode = 'Оценки двух экспертов' if expert else 'Решение координатора'
        if not is_student:
            register = ''
            if settings:
                label = 'Рейтинг и бюджет' if expert else 'Реестр и бюджет'
                register = f'<a class="button" href="/contests/{key}/ranking">{label}</a>'
                if profile:
                    register = f'<a class="button" href="/contests/{key}/distribution">Рейтинг и распределение бюджета</a>' + register
            if not self.db.execute('SELECT 1 FROM applications WHERE contest_id=? LIMIT 1', (key,)).fetchone():
                register += f'<a class="button secondary" href="/contests/{key}/edit">Редактировать настройки</a>'
            content = (f'<div class="actions">{register}<a class="button secondary" href="/contests/{key}/reuse">'
                       f'Повторить конкурс</a></div><h2 class="section-title">Реестр заявок</h2>{content}')
        if is_student:
            existing = self.db.execute('SELECT id,status FROM applications WHERE contest_id=? AND student_id=?',
                                       (key, self.user['id'])).fetchone()
            if existing:
                content = f'<section class="panel"><h2>Ваша заявка</h2>{pill(existing["status"])} ' \
                          f'<a class="button secondary" href="/applications/{existing["id"]}">Открыть заявку →</a></section>'
            elif opened:
                draft = self.db.execute('SELECT content FROM application_drafts WHERE contest_id=? AND student_id=?',
                                        (key,self.user['id'])).fetchone()
                saved = json.loads(draft[0]) if draft else {}
                policy_limit = self.finance_policy(key)
                finance_mode = profile['finance_mode'] if profile else 'detailed' if policy_limit is not None else 'legacy'
                amount_input = ''
                if finance_mode == 'detailed':
                    sketch = saved.get('budget_rows')
                    amount_input = budget_editor(row['budget'], policy_limit, sketch or (),
                                                 allow_labor=not (profile and profile['track'] == 'social'))
                elif finance_mode in ('simple','legacy'):
                    amount_input = (f'<label>Запрашиваемая сумма, ₽<input type="number" name="amount" min="1" max="{row["budget"]}" '
                                    f'value="{esc(saved.get("amount",""))}" required></label>')
                    if finance_mode == 'simple':
                        amount_input += ('<label>Обоснование запрашиваемой суммы<textarea name="justification" '
                                         f'minlength="5" maxlength="400" required>{esc(saved.get("justification",""))}</textarea></label>')
                disabled = 'disabled' if finance_mode == 'detailed' else ''
                marker = '<span class="pill">Черновик</span>' if draft else ''
                content = f'''<section class="panel"><h2>Подать заявку</h2>{marker}<form method="post" class="form" action="/contests/{key}/apply">
                  {self.csrf()}<label>Название проекта<input name="title" minlength="4" maxlength="100" value="{esc(saved.get("title",""))}" required></label>
                  <label>Описание проекта<textarea name="summary" rows="3" minlength="12" maxlength="2000" required>{esc(saved.get("summary",""))}</textarea></label>
                  {amount_input}<div class="actions"><button class="button" type="submit" {disabled}>Отправить заявку</button>
                  <button class="button secondary" type="submit" name="intent" value="draft" formnovalidate>Сохранить черновик</button></div></form></section>'''
            else:
                content = '<p class="empty">Приём заявок завершён.</p>'
        limits = '' if profile and profile['finance_mode'] == 'none' else f'<span>Лимит на заявку {money(row["budget"])}</span>'
        track = f'<span>{TRACKS[profile["track"]]} · {MODES[profile["finance_mode"]]}</span>' if profile else ''
        self.page(row['title'], f'''<a class="back" href="/">← Конкурсы</a><h1>{esc(row['title'])}</h1>
          <div class="facts"><span>Приём до {local_date(row['deadline'])} включительно (МСК)</span>
          {limits}{track}<span>{mode}</span></div><p class="description">{esc(row['description'])}</p>{criteria}{content}''')

    def save_draft(self, key, values):
        self.db.execute('BEGIN IMMEDIATE')
        contest = self.load_contest(key)
        if contest['deadline'] < today().isoformat() or self.db.execute(
                'SELECT 1 FROM applications WHERE contest_id=? AND student_id=?', (key,self.user['id'])).fetchone():
            raise PageError(409, 'Для этого конкурса черновик уже недоступен.')
        content = {name: values.get(name, '')[:maximum] for name, maximum in
                   [('title', 100),('summary', 2000),('amount', 9),('justification', 400)]}
        try:
            rows = json.loads(values.get('budget_rows', '[]'))
        except (ValueError, RecursionError):
            rows = []
        if isinstance(rows, list):
            content['budget_rows'] = [row for row in rows[:10] if isinstance(row, dict)
                                      and all(isinstance(value, str) for value in row.values())]
        self.db.execute('INSERT INTO application_drafts VALUES (?,?,?) ON CONFLICT(contest_id,student_id) '
                        'DO UPDATE SET content=excluded.content', (key,self.user['id'],json.dumps(content)))
        self.db.commit()
        self.redirect(f'/contests/{key}?notice=draft_saved')

    def submit(self, key, values):
        row = self.load_contest(key)
        if row['deadline'] < today().isoformat():
            raise PageError(409, 'Срок приёма заявок истёк.')
        title = field(values, 'title', 'Название проекта', 4, 100)
        summary = field(values, 'summary', 'Описание проекта', 12, 2000)
        self.db.execute('BEGIN IMMEDIATE')
        row = self.load_contest(key)
        if row['deadline'] < today().isoformat():
            raise PageError(409, 'Срок приёма заявок истёк.')
        policy_limit = self.finance_policy(key)
        profile = self.grant_profile(key)
        mode = profile['finance_mode'] if profile else 'detailed' if policy_limit is not None else 'legacy'
        plan = None
        if mode == 'none':
            amount = 0
        elif mode == 'detailed':
            plan, amount = parse_plan(values.get('budget_rows', ''), row['budget'], policy_limit)
        else:
            amount = positive(values, 'amount', 'Запрашиваемая сумма', row['budget'])
            if mode == 'simple':
                note = field(values, 'justification', 'Обоснование запрашиваемой суммы', 5, 400)
                plan = [('other','Расходы по проекту',1,amount,note,'')]
        new = self.db.execute(
            'INSERT INTO applications (contest_id,student_id,title,summary,amount) VALUES (?,?,?,?,?) '
            'ON CONFLICT(contest_id,student_id) DO NOTHING', (key, self.user['id'], title, summary, amount))
        if new.rowcount != 1:
            raise PageError(409, 'На этот конкурс уже подана ваша заявка.')
        self.db.execute('DELETE FROM application_drafts WHERE contest_id=? AND student_id=?', (key,self.user['id']))
        if plan is not None:
            self.insert_budget(new.lastrowid, plan)
        self.db.execute('INSERT INTO status_events (application_id,actor_id,status) VALUES (?,?,?)',
                        (new.lastrowid, self.user['id'], 'submitted'))
        self.touch_application(new.lastrowid)
        self.db.commit()
        self.redirect(f'/applications/{new.lastrowid}?notice=submitted')

    def entry_list(self):
        student = self.user['role'] == 'student'
        condition = 'a.student_id=?' if student else 'c.organizer_id=?'
        title = 'Мои заявки' if student else 'Заявки на мои конкурсы'
        drafts = ''
        if student:
            rows = self.db.execute('SELECT c.id,c.title FROM application_drafts d JOIN contests c ON c.id=d.contest_id '
                                   'WHERE d.student_id=? ORDER BY c.id DESC', (self.user['id'],)).fetchall()
            links = ''.join(f'<li><a href="/contests/{row["id"]}">{esc(row["title"])}</a> · Черновик</li>' for row in rows)
            drafts = f'<section class="panel finance-section"><h2>Черновики</h2><ul>{links}</ul></section>' if links else ''
        self.page(title, f'<h1>{title}</h1>{drafts}{self.list_table(condition, self.user["id"])}')

    def list_table(self, condition, key):
        organizer = self.user['role'] == 'organizer'
        rows = self.db.execute("""
            SELECT a.*, c.id AS contest_key, c.title AS contest,
              (SELECT state FROM project_reports r WHERE r.application_id=a.id ORDER BY id DESC LIMIT 1) AS report_state,
              (SELECT state FROM budget_versions b WHERE b.application_id=a.id ORDER BY id DESC LIMIT 1) AS plan_state,
              EXISTS(SELECT 1 FROM budget_changes b WHERE b.application_id=a.id AND b.state='pending') AS change_pending,
              MAX(COALESCE(c.updated_at,c.published_at), COALESCE(MAX(a.updated_at) OVER (PARTITION BY c.id),''))
                AS contest_activity
            FROM contests c LEFT JOIN applications a ON a.contest_id=c.id
            """ + f'WHERE {condition} ORDER BY ' + (
                'contest_activity DESC, contest_key DESC, a.updated_at DESC, a.id DESC' if organizer else 'a.id DESC'
            ), (key,)).fetchall()
        if not rows:
            return '<p class="empty">Заявок пока нет.</p>'
        content = []
        contest_key = None
        for row in rows:
            if organizer and contest_key != row['contest_key']:
                contest_key = row['contest_key']
                content.append(f'<tr class="queue-contest"><th scope="row" colspan="3"><a href="/contests/{contest_key}">'
                               f'{esc(row["contest"])}</a></th><td>{moscow_time(row["contest_activity"])}</td></tr>')
            if row['id'] is None:
                content.append('<tr><td colspan="4">Заявок пока нет.</td></tr>')
                continue
            status = self.state_badge(row, row['report_state'], row['plan_state'], row['change_pending'])
            if organizer and row['change_pending']:
                status += f'<small><a href="/applications/{row["id"]}/finance#budget-change">Открыть запрос</a></small>'
            amount = money(row['amount']) if row['amount'] else '—'
            context = '' if organizer else f'<small>{esc(row["contest"])}</small>'
            activity = f'<td>{moscow_time(row["updated_at"])}</td>' if organizer else ''
            content.append(f'<tr><td><a href="/applications/{row["id"]}">{esc(row["title"])}</a>'
                           f'{context}</td><td>{amount}</td><td>{status}</td>{activity}</tr>')
        time_head = '<th>Последнее изменение (МСК)</th>' if organizer else ''
        return ('<div class="tablewrap"><table><thead><tr><th>Проект</th><th>Запрос</th><th>Статус</th>'
                f'{time_head}</tr></thead><tbody>' + ''.join(content) + '</tbody></table></div>')

    def touch_application(self, key):
        self.db.execute("UPDATE applications SET updated_at=strftime('%Y-%m-%d %H:%M:%f','now') WHERE id=?", (key,))

    def load_application(self, key):
        if self.user['role'] == 'expert':
            raise PageError(404, 'Откройте заявку из очереди эксперта.')
        owner = 'a.student_id' if self.user['role'] == 'student' else 'c.organizer_id'
        row = self.db.execute(
            'SELECT a.*, c.title AS contest, u.name AS student FROM applications a '
            'JOIN contests c ON c.id=a.contest_id JOIN users u ON u.id=a.student_id '
            f'WHERE a.id=? AND {owner}=?', (key, self.user['id'])).fetchone()
        if not row:
            raise PageError(404, 'Заявка не найдена в вашем кабинете.')
        return row

    def application(self, key):
        row = self.load_application(key)
        student = self.user['role'] == 'student'
        options = TRANSITIONS.get(row['status'], ())
        controls = ''
        settings = self.contest_settings(row['contest_id'])
        total = settings['total_budget'] if settings else None
        expert = self.uses_experts(settings)
        if total is not None and row['status'] == 'review':
            if expert and self.completed_reviews(key) < 2:
                options = ()
            elif self.approved_total(row['contest_id']) + row['amount'] > total:
                options = ('rejected',)
        finance_version = self.latest_budget(key)
        if finance_version and finance_version['state'] == 'returned':
            options = ()
        if self.grant_profile(row['contest_id']) and row['status'] == 'review':
            count = self.db.execute('SELECT COUNT(*) FROM coordinator_scores WHERE application_id=?', (key,)).fetchone()[0]
            if count != len(self.criteria(row['contest_id'])):
                options = ()
        if options and not student:
            actions = ''.join(f'<button class="button {"secondary" if status == "rejected" else ""}" name="status" value="{status}">'
                              f'{ {"review":"Начать рассмотрение","approved":"Одобрить","rejected":"Отклонить"}[status]}</button>'
                              for status in options)
            comment = ('<label>Комментарий к решению<textarea name="comment" rows="2" minlength="5" maxlength="500" required></textarea></label>'
                       if row['status'] == 'review' else '')
            controls = f'<form class="form" method="post" action="/applications/{key}/decision">{self.csrf()}{comment}<div class="actions">{actions}</div></form>'
        if not student and expert:
            controls = self.review_controls(row) + controls
        timeline = self.application_timeline(key)
        comment = f'<div class="result"><strong>Комментарий организатора</strong><p>{esc(row["comment"])}</p></div>' if row['comment'] else ''
        report_summary = self.report_summary(key) if row['status'] == 'approved' else ''
        finance_link = ''
        if finance_version:
            finance_link = (f'<div class="actions report-entry"><a class="button secondary" href="/applications/{key}/finance">'
                            'Смета и расходы</a></div>')
        latest_result = self.latest_report(key)
        change_pending = self.pending_budget_change(key)
        new_status = self.state_badge(row, latest_result['state'] if latest_result else None,
                                      finance_version['state'] if finance_version else None, change_pending)
        if change_pending:
            action = 'Открыть запрос на согласование' if not student else 'Посмотреть запрос'
            finance_link = (f'<p class="notice pending-notice">Изменение сметы ждёт решения координатора. '
                            f'<a href="/applications/{key}/finance#budget-change">{action}</a></p>' + finance_link)
        if student and latest_result and latest_result['state'] == 'accepted':
            report_summary += (f'<div class="actions report-entry"><a class="button" href="/applications/{key}/certificate">'
                               'Скачать сертификат о реализации гранта</a></div>')
        sheet = self.score_sheet(row) if not student and row['status'] == 'review' and (
            not finance_version or finance_version['state'] != 'returned') else ''
        amount = f'<strong>{money(row["amount"])}</strong>' if row['amount'] else ''
        back = '/my' if student else '/queue'
        self.page(row['title'], f'''<a class="back" href="{back}">← Заявки</a><div class="heading">
          <div><p class="eyebrow">Заявка №{key} · {esc(row['contest'])}</p><h1>{esc(row['title'])}</h1></div>{new_status}</div>
          <div class="detail"><section class="panel"><h2>О проекте</h2><p>{esc(row['summary'])}</p>
          <div class="facts"><span>{esc(row['student'])}</span>{amount}</div>
          {controls}{comment}{finance_link}{report_summary}</section><section class="panel"><h2>История статусов</h2><ol class="timeline">{timeline}</ol>{sheet}</section></div>''')

    def application_state(self, row, report=None, plan=None, change_pending=False):
        if row['status'] == 'approved':
            if change_pending:
                return 'Согласование сметы'
            return {'accepted': 'Завершено', 'pending': 'Проверка отчета', 'returned': 'На доработке'}.get(report, 'Одобрено / В работе')
        if row['status'] == 'rejected':
            return 'Отклонено'
        return 'На доработке' if plan == 'returned' else STATUSES[row['status']]

    def state_badge(self, row, report=None, plan=None, change_pending=False):
        label = self.application_state(row, report, plan, change_pending)
        color = 'review' if change_pending else row['status']
        return f'<span class="pill {color}">{label}</span>'

    def application_timeline(self, key):
        events = self.db.execute("""
            SELECT happened_at, status, 0 AS source, id AS seq, 0 AS step
            FROM status_events WHERE application_id=?
            UNION ALL
            SELECT submitted_at, 'report_sent', 1, id, 0
            FROM project_reports WHERE application_id=?
            UNION ALL
            SELECT reviewed_at, state, 1, id, 1
            FROM project_reports WHERE application_id=? AND reviewed_at IS NOT NULL
            UNION ALL
            SELECT created_at, 'change_sent', 2, id, 0
            FROM budget_changes WHERE application_id=?
            UNION ALL
            SELECT reviewed_at, 'change_' || state, 2, id, 1
            FROM budget_changes WHERE application_id=? AND reviewed_at IS NOT NULL
            ORDER BY happened_at, source, seq, step
        """, (key, key, key, key, key)).fetchall()
        report_events = {
            'report_sent': 'Отчёт отправлен на проверку',
            'returned': 'Отчёт возвращён на доработку',
            'accepted': 'Отчёт принят',
            'change_sent': 'Запрошено изменение сметы',
            'change_accepted': 'Новая смета утверждена',
            'change_rejected': 'Изменение сметы отклонено',
        }
        html = []
        for event in events:
            label = (f'<span class="pill">{report_events[event["status"]]}</span>'
                     if event['source'] else pill(event['status']))
            html.append(f'<li>{label}<small>{moscow_time(event["happened_at"])}</small></li>')
        return ''.join(html)

    def report_summary(self, key):
        url = f'/applications/{key}/report'
        report = self.latest_report(key)
        status = REPORT_STATES[report['state']] if report else 'Ожидает отчёта'
        preview = ''
        if report:
            photo = f'{url}/photo/{report["id"]}'
            preview = (f'<a class="report-preview" href="{photo}">'
                       f'<img src="{photo}" alt="Фото результата проекта"></a>')
        return (f'<section class="review-box"><h2>Отчёт о результате</h2>'
                f'<p>Статус <strong>{status}</strong></p>{preview}'
                f'<a class="button secondary" href="{url}">Отчёт о результате</a></section>')

    def decide(self, key, values):
        self.db.execute('BEGIN IMMEDIATE')
        row = self.load_application(key)
        status = values.get('status', '')
        self.finance_ready_for_review(key)
        if status not in TRANSITIONS.get(row['status'], ()):
            raise PageError(409, 'Этот переход недоступен для текущего статуса.')
        comment = field(values, 'comment', 'Комментарий к решению', 5, 500) if status != 'review' else ''
        settings = self.contest_settings(row['contest_id'])
        total = settings['total_budget'] if settings else None
        if total is not None and status in ('approved', 'rejected'):
            if self.uses_experts(settings) and self.completed_reviews(key) != 2:
                raise PageError(409, 'Дождитесь двух экспертных оценок.')
            if status == 'approved' and self.approved_total(row['contest_id']) + row['amount'] > total:
                raise PageError(409, 'Общего бюджета недостаточно для одобрения заявки.')
        if status == 'approved':
            rules = self.criteria(row['contest_id'])
            count = self.db.execute('SELECT COUNT(*) FROM coordinator_scores WHERE application_id=?', (key,)).fetchone()[0]
            if rules and count != len(rules):
                raise PageError(409, 'Заполните оценочный лист куратора.')
            self.finance_approved(key)
        self.db.execute("UPDATE applications SET status=?,comment=? WHERE id=?",
                        (status, comment, key))
        self.db.execute('INSERT INTO status_events (application_id,actor_id,status,comment) VALUES (?,?,?,?)',
                        (key, self.user['id'], status, comment))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}?notice=saved')


    def contest_settings(self, key):
        return self.db.execute('SELECT total_budget,evaluation FROM contest_review WHERE contest_id=?',
                               (key,)).fetchone()

    @staticmethod
    def uses_experts(settings):
        return settings is not None and settings['evaluation'] == 'expert'

    def approved_total(self, key):
        return self.db.execute(
            "SELECT COALESCE(SUM(amount),0) FROM applications WHERE contest_id=? AND status='approved'",
            (key,)).fetchone()[0]

    def completed_reviews(self, key):
        return self.db.execute(
            'SELECT COUNT(*) FROM expert_reviews WHERE application_id=? AND submitted_at IS NOT NULL',
            (key,)).fetchone()[0]

    def review_controls(self, entry):
        key = entry['id']
        reviews = self.db.execute(
            'SELECT r.*, u.name FROM expert_reviews r JOIN users u ON u.id=r.expert_id '
            'WHERE application_id=? ORDER BY u.name', (key,)).fetchall()
        roster = ''.join(
            f'<li>{esc(row["name"])} — {self.review_label(row)}</li>' for row in reviews
        )
        form = ''
        if entry['status'] == 'review' and len(reviews) < 2:
            experts = self.db.execute(
                "SELECT id,name FROM users WHERE role='expert' AND id NOT IN "
                "(SELECT expert_id FROM expert_reviews WHERE application_id=?) ORDER BY name", (key,))
            options = ''.join(f'<option value="{u["id"]}">{esc(u["name"])}</option>' for u in experts)
            if options:
                form = (f'<form class="form" action="/applications/{key}/assign" method="post">{self.csrf()}'
                        f'<label>Эксперт<select name="expert_id">{options}</select></label>'
                        '<div><button class="button secondary">Назначить эксперта</button></div></form>')
        total = self.contest_settings(entry['contest_id'])['total_budget']
        remaining = total - self.approved_total(entry['contest_id'])
        done = sum(row['submitted_at'] is not None for row in reviews)
        score = f'<p>Итог в рейтинге: <strong>{sum(self.points(r) for r in reviews)/2:.1f} / 100</strong></p>' if done == 2 else ''
        return (f'<div class="review-box"><h2>Экспертиза</h2><p>Готово оценок: {done} из 2. '
                f'Остаток бюджета: {money(remaining)}.</p><ul>{roster}</ul>{score}{form}'
                f'<a href="/contests/{entry["contest_id"]}/ranking">Рейтинг и бюджет →</a></div>')

    @staticmethod
    def points(row):
        return sum(row[key] * weight for key, _, weight in RUBRIC) / 5

    def review_label(self, row):
        if row['submitted_at'] is None:
            return 'ожидается'
        parts = ' / '.join(str(row[key]) for key, _, _ in RUBRIC)
        return f'{self.points(row):.1f} / 100 · оценки {parts}'

    def assign(self, key, values):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE')
        entry = self.load_application(key)
        self.finance_ready_for_review(key)
        if entry['status'] != 'review' or not self.uses_experts(self.contest_settings(entry['contest_id'])):
            raise PageError(409, 'Назначение доступно на этапе рассмотрения конкурса с экспертизой.')
        expert_id = positive(values, 'expert_id', 'Эксперт', 999999999)
        if not self.db.execute("SELECT 1 FROM users WHERE id=? AND role='expert'", (expert_id,)).fetchone():
            raise PageError(422, 'Выберите эксперта из списка.')
        assigned = self.db.execute('SELECT expert_id FROM expert_reviews WHERE application_id=?', (key,)).fetchall()
        if len(assigned) >= 2 or expert_id in {row[0] for row in assigned}:
            raise PageError(409, 'Требуются два разных эксперта.')
        self.db.execute('INSERT INTO expert_reviews (application_id,expert_id) VALUES (?,?)', (key, expert_id))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}?notice=assigned')

    def expert_queue(self):
        rows = self.db.execute(
            'SELECT a.id,a.title,a.amount,c.title AS contest,r.submitted_at FROM expert_reviews r '
            'JOIN applications a ON a.id=r.application_id JOIN contests c ON c.id=a.contest_id '
            'WHERE r.expert_id=? ORDER BY r.submitted_at IS NOT NULL,a.id DESC', (self.user['id'],)).fetchall()
        items = ''.join(
            f'<tr><td><a href="/reviews/{r["id"]}">{esc(r["title"])}</a></td><td>{esc(r["contest"])}</td>'
            f'<td>{money(r["amount"])}</td><td>{"Оценка сдана" if r["submitted_at"] else "Ожидает оценки"}</td></tr>'
            for r in rows
        )
        self.page('Назначенные заявки', '<h1>Назначенные заявки</h1>'
                  '<p>Оценки каждого эксперта сохраняются отдельно.</p><section class="table-wrap">'
                  '<table><thead><tr><th>Проект</th><th>Конкурс</th><th>Запрос</th><th>Экспертиза</th>'
                  f'</tr></thead><tbody>{items or "<tr><td colspan=4>Назначений пока нет.</td></tr>"}</tbody></table></section>')

    def load_review(self, key):
        self.require_role('expert')
        row = self.db.execute(
            'SELECT a.title,a.summary,a.amount,a.status,r.* FROM expert_reviews r '
            'JOIN applications a ON a.id=r.application_id WHERE a.id=? AND r.expert_id=?',
            (key, self.user['id'])).fetchone()
        if not row:
            raise PageError(404, 'Эта заявка вам не назначена.')
        return row

    def expert_card(self, key):
        row = self.load_review(key)
        latest = self.latest_budget(key)
        if latest and latest['state'] == 'returned':
            form = '<p class="notice">Смета возвращена. Дождитесь новой версии.</p>'
        elif row['submitted_at']:
            form = f'<p class="notice">Оценка сохранена. {self.review_label(row)}</p>'
        else:
            fields = ''.join(
                f'<label>{label} · вес {weight}%<select name="{field_name}" required>'
                '<option value="">Выберите балл</option>'
                + ''.join(f'<option value="{n}">{n}</option>' for n in range(6))
                + '</select></label>' for field_name, label, weight in RUBRIC
            )
            form = (f'<form class="form" action="/reviews/{key}" method="post">{self.csrf()}'
                    f'{fields}<p>0 — критерий не выполнен, 5 — выполнен полностью.</p>'
                    '<div><button class="button">Отправить оценку</button></div></form>')
        plan = plan_table(self.budget_items(latest['id'])) if latest else ''
        self.page(row['title'], f'<a class="back" href="/">← Назначенные заявки</a><h1>{esc(row["title"])}</h1>'
                  '<div class="review-grid"><section class="panel"><h2>Заявка на грант</h2>'
                  f'<p>{esc(row["summary"])}</p><p><strong>{money(row["amount"])}</strong></p></section>'
                  f'<section class="panel"><h2>Оценка по критериям</h2>{form}</section></div>{plan}')

    def score(self, key, values):
        self.require_role('expert')
        self.db.execute('BEGIN IMMEDIATE')
        row = self.load_review(key)
        self.finance_ready_for_review(key)
        if row['submitted_at'] or row['status'] != 'review':
            raise PageError(409, 'Оценка уже сдана или рассмотрение завершено.')
        grades = [values.get(name, '') for name, _, _ in RUBRIC]
        if any(grade not in ('0', '1', '2', '3', '4', '5') for grade in grades):
            raise PageError(422, 'Выберите целый балл от 0 до 5 по каждому критерию.')
        self.db.execute('UPDATE expert_reviews SET impact=?,feasibility=?,budget_score=?,'
                        'submitted_at=CURRENT_TIMESTAMP WHERE application_id=? AND expert_id=?',
                        (*map(int, grades), key, self.user['id']))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/reviews/{key}?notice=scored')

    def ranking(self, key, download):
        self.require_role('organizer')
        contest = self.load_contest(key)
        settings = self.contest_settings(key)
        if contest['organizer_id'] != self.user['id'] or settings is None:
            raise PageError(404, 'Реестр не найден в вашем кабинете.')
        total = settings['total_budget']
        expert = self.uses_experts(settings)
        self.db.execute('BEGIN')
        rows = self.db.execute('''
            SELECT a.*, COUNT(r.submitted_at) AS scored,
                   CASE WHEN COUNT(r.submitted_at)=2 THEN
                   SUM(40*r.impact+35*r.feasibility+25*r.budget_score)/10.0 END AS score
            FROM applications a LEFT JOIN expert_reviews r ON a.id=r.application_id
            WHERE a.contest_id=? GROUP BY a.id ORDER BY score DESC, a.id
        ''', (key,)).fetchall()
        used = self.approved_total(key)
        ranked = []
        last_score = None
        rank = None
        for position, row in enumerate(rows, 1):
            if row['score'] is None:
                rank = None
            elif row['score'] != last_score:
                rank = position
            last_score = row['score']
            ranked.append((rank, row))
        if download:
            return self.ranking_csv(key, total, used, ranked, expert)
        body = ''
        for rank, row in ranked:
            project = f'<td><a href="/applications/{row["id"]}">{esc(row["title"])}</a></td>'
            prefix = f'<td>{rank or "—"}</td>' if expert else ''
            score = format(row['score'], '.1f') if rank else '—'
            grades = f'<td>{row["scored"]}/2</td><td><strong>{score}</strong></td>' if expert else ''
            body += (f'<tr>{prefix}{project}{grades}<td>{money(row["amount"])}</td>'
                     f'<td>{pill(row["status"])}</td></tr>')
        title = 'Рейтинг и бюджет' if expert else 'Реестр и бюджет'
        description = ('Средний взвешенный балл двух экспертов, максимум 100.'
                       if expert else 'Решения принимает координатор без экспертных оценок.')
        columns = ('<th>Место</th><th>Проект</th><th>Оценки</th><th>Балл</th>' if expert else '<th>Проект</th>')
        body = body or f'<tr><td colspan="{6 if expert else 3}">Заявок пока нет.</td></tr>'
        self.page(title, f'<a class="back" href="/contests/{key}">← {esc(contest["title"])}</a>'
                  f'<div class="heading"><div><h1>{title}</h1><p>{description}</p></div>'
                  f'<a class="button secondary" href="/contests/{key}/ranking/csv">Скачать CSV</a></div>'
                  '<div class="stats"><div class="stat"><span>Бюджет конкурса</span>'
                  f'<strong>{money(total)}</strong></div><div class="stat"><span>Одобрено</span>'
                  f'<strong>{money(used)}</strong></div><div class="stat"><span>Доступный остаток</span>'
                  f'<strong>{money(total-used)}</strong></div></div><section class="table-wrap">'
                  f'<table><thead><tr>{columns}<th>Запрошено</th><th>Решение</th></tr></thead><tbody>{body}'
                  '</tbody></table></section>')

    def ranking_csv(self, key, total, used, ranked, expert):
        def spreadsheet_text(value):
            if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')):
                return "'" + value
            return value

        stream = io.StringIO(newline='')
        export = csv.writer(stream, delimiter=';')
        columns = ['Проект', 'Запрошено (₽)', 'Решение', 'Комментарий', 'Бюджет конкурса (₽)', 'Остаток (₽)']
        if expert:
            columns = ['Место', 'Оценки получены', 'Балл из 100'] + columns
        export.writerow(columns)
        for rank, row in ranked:
            cells = [spreadsheet_text(row['title']), row['amount'], STATUSES[row['status']],
                     spreadsheet_text(row['comment']), total, total-used]
            if expert:
                score = f'{row["score"]:.1f}'.replace('.', ',') if rank else ''
                cells = [rank, row['scored'], score] + cells
            export.writerow(cells)
        self.response(200, stream.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8',
                      [('Content-Disposition', f'attachment; filename="grantdesk-ranking-{key}.csv"')])


    def reporting_requires_expenses(self, contest_id):
        row = self.db.execute('SELECT expenses_required FROM contest_reporting WHERE contest_id=?',
                              (contest_id,)).fetchone()
        return row is not None and bool(row[0])

    def report_application(self, key):
        entry = self.load_application(key)
        if entry['status'] != 'approved':
            raise PageError(404, 'Отчёт доступен после одобрения заявки.')
        return entry

    def latest_report(self, key):
        return self.db.execute(
            'SELECT id,result,expenses,state,feedback,submitted_at,reviewed_at FROM project_reports '
            'WHERE application_id=? ORDER BY id DESC LIMIT 1', (key,)).fetchone()

    def report_card(self, key):
        entry = self.report_application(key)
        report = self.latest_report(key)
        student = self.user['role'] == 'student'
        controls = ''
        detailed = self.latest_budget(key) is not None
        financial_link = (f'<p><a href="/applications/{key}/finance">Финансовый отчёт и подтверждающие документы</a></p>'
                          if detailed else '')
        current = '<p>Студент ещё не отправил отчёт.</p>'
        if report:
            state = REPORT_STATES[report['state']]
            expenses = '' if report['expenses'] is None else f'<p>Расходы по отчёту: {money(report["expenses"])}</p>'
            feedback = (f'<p class="notice">Комментарий координатора: {esc(report["feedback"])}</p>'
                        if report['feedback'] else '')
            current = (f'<p class="report-status"><strong>{state}</strong></p>'
                       f'<p>Отправлен {moscow_time(report["submitted_at"])} (МСК)</p><p>{esc(report["result"])}</p>'
                       f'{expenses}<img class="report-photo" src="/applications/{key}/report/photo/{report["id"]}" '
                       f'alt="Фото, приложенное к отчёту">{feedback}')
        if student and (report is None or report['state'] == 'returned'):
            expenses = ''
            if self.reporting_requires_expenses(entry['contest_id']) and not detailed:
                expenses = ('<label>Фактические расходы, ₽<input type="number" name="expenses" '
                            'min="0" max="999999999" step="1" required></label>')
            controls = (f'<form class="form" action="/applications/{key}/report" method="post" '
                        f'enctype="multipart/form-data">{self.csrf()}'
                        '<label>Что сделано<textarea name="result" rows="4" minlength="12" maxlength="2000" '
                        'required></textarea></label>'
                        '<label>Фото результата<input type="file" name="photo" accept=".jpg,.jpeg,.png,image/jpeg,image/png" '
                        'required></label><p>Одна фотография JPG или PNG, до 5 МБ.</p>'
                        f'{expenses}<div><button class="button">Отправить отчёт</button></div></form>')
        if not student and report and report['state'] == 'pending':
            controls = (f'<form class="form" action="/applications/{key}/report/decision" method="post">{self.csrf()}'
                        f'<input type="hidden" name="report_id" value="{report["id"]}">'
                        '<label>Комментарий к отчёту<textarea name="feedback" rows="3" maxlength="500"></textarea></label>'
                        '<p>При возврате укажите, что нужно исправить.</p>'
                        '<div class="actions"><button class="button" name="state" value="accepted">Принять отчёт</button>'
                        '<button class="button secondary" name="state" value="returned">Вернуть на доработку</button></div></form>')
        history = self.db.execute(
            'SELECT id,state,feedback,submitted_at FROM project_reports WHERE application_id=? ORDER BY id DESC',
            (key,)).fetchall()
        previous = ''
        for version in history[1:]:
            note = ' · ' + esc(version['feedback']) if version['feedback'] else ''
            state = REPORT_STATES[version['state']]
            previous += (f'<li>{state} · {moscow_time(version["submitted_at"])} · '
                         f'<a href="/applications/{key}/report/photo/{version["id"]}">Фото этой версии</a>{note}</li>')
        archive = f'<details><summary>Предыдущие версии</summary><ul>{previous}</ul></details>' if previous else ''
        self.page('Отчёт о результате', f'<a class="back" href="/applications/{key}">← Заявка</a>'
                  f'<h1>Отчёт о результате</h1><p>{esc(entry["title"])} · {esc(entry["contest"])}</p>'
                  f'<div class="report-layout"><section class="panel"><h2>Последняя версия</h2>{current}{financial_link}{archive}</section>'
                  + (f'<section class="panel"><h2>{"Отправка отчёта" if student else "Проверка отчёта"}</h2>'
                     f'{controls}</section>' if controls else '') + '</div>')

    def multipart_fields(self, file_field, allowed_fields, *, optional=False):
        try:
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            raise PageError(400, 'Не удалось прочитать отчёт.')
        if not 0 < size <= MAX_PHOTO_BYTES + 32768:
            raise PageError(413, 'Вложение должно занимать до 5 МБ.')
        content_type = self.headers.get('Content-Type', '')
        if self.headers.get_content_type() != 'multipart/form-data' or not self.headers.get_boundary():
            raise PageError(415, 'Ожидается форма с вложением.')
        prefix = f'Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n'.encode()
        message = BytesParser(policy=policy.default).parsebytes(prefix + self.rfile.read(size))
        pieces = list(message.iter_parts())
        if message.defects or not 1 <= len(pieces) <= len(allowed_fields) + 1:
            raise PageError(400, 'Форма отчёта повреждена.')
        values = {}
        photo = None
        file_seen = False
        for part in pieces:
            name = part.get_param('name', header='content-disposition')
            data = part.get_payload(decode=True)
            if part.defects or part.is_multipart() or data is None or part.get_content_disposition() != 'form-data':
                raise PageError(400, 'Не удалось прочитать вложение.')
            if name == file_field and not file_seen and (part.get_filename() or (optional and not data)):
                file_seen = True
                photo = data if part.get_filename() else None
            elif name in allowed_fields and name not in values and not part.get_filename() and len(data) <= 8192:
                try:
                    values[name] = data.decode('utf-8')
                except UnicodeDecodeError:
                    raise PageError(400, 'Текст отчёта должен быть в UTF-8.')
            else:
                raise PageError(400, 'В форме есть неизвестное или повторное поле.')
        if (photo is None and not optional) or (photo is not None and not 0 < len(photo) <= MAX_PHOTO_BYTES):
            raise PageError(422, 'Приложите один файл до 5 МБ.')
        return values, photo

    def upload_form(self):
        values, photo = self.multipart_fields('photo', {'csrf', 'result', 'expenses'})
        return values, photo, photo_format(photo)

    def submit_report(self, key):
        self.require_role('student')
        self.report_application(key)
        values, photo, mime = self.upload_form()
        self.verify_csrf(values)
        result = field(values, 'result', 'Что сделано', 12, 2000)
        self.db.execute('BEGIN IMMEDIATE')
        entry = self.report_application(key)
        latest = self.latest_report(key)
        if latest and latest['state'] != 'returned':
            raise PageError(409, 'Новая версия доступна после возврата на доработку.')
        expenses = None
        if self.reporting_requires_expenses(entry['contest_id']) and self.latest_budget(key) is None:
            raw = values.get('expenses', '')
            if not re.fullmatch(r'[0-9]{1,9}', raw):
                raise PageError(422, 'Укажите фактические расходы целым числом рублей. Допускается 0.')
            expenses = int(raw)
        self.db.execute('INSERT INTO project_reports (application_id,result,expenses,photo_type,photo) VALUES (?,?,?,?,?)',
                        (key, result, expenses, mime, photo))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/report?notice=report_sent')

    def decide_report(self, key, values):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE')
        entry = self.report_application(key)
        report = self.latest_report(key)
        if not report or report['state'] != 'pending' or values.get('report_id') != str(report['id']):
            raise PageError(409, 'Эта версия уже рассмотрена. Обновите страницу.')
        state = values.get('state')
        if state not in ('accepted', 'returned'):
            raise PageError(422, 'Выберите решение по отчёту.')
        if state == 'accepted':
            open_items = self.db.execute("SELECT 1 FROM milestones WHERE application_id=? AND accepted_at IS NULL", (key,)).fetchone()
            open_receipts = self.db.execute('SELECT 1 FROM expense_receipts r JOIN budget_items i ON i.id=r.item_id '
                                            "JOIN budget_versions v ON v.id=i.version_id WHERE v.application_id=? AND r.state='pending'",
                                            (key,)).fetchone()
            open_changes = self.db.execute("SELECT 1 FROM budget_changes WHERE application_id=? AND state='pending'",(key,)).fetchone()
            if open_items or open_receipts or open_changes:
                raise PageError(409, 'Перед принятием результата проверьте контрольные точки, документы и запросы на изменение сметы.')
            if self.latest_budget(key) and self.reporting_requires_expenses(entry['contest_id']):
                accepted = self.db.execute('SELECT 1 FROM expense_receipts r JOIN budget_items i ON i.id=r.item_id '
                                           'JOIN budget_versions v ON v.id=i.version_id '
                                           "WHERE v.application_id=? AND r.state='accepted' LIMIT 1", (key,)).fetchone()
                if not accepted:
                    raise PageError(409, 'По правилам конкурса перед принятием результата подтвердите хотя бы один расход.')
        feedback = field(values, 'feedback', 'Комментарий', 5 if state == 'returned' else 0, 500)
        self.db.execute('UPDATE project_reports SET state=?,feedback=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=?',
                        (state, feedback, report['id']))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/report?notice=report_saved')

    def report_photo(self, key, report_id):
        self.report_application(key)
        row = self.db.execute('SELECT photo_type,photo FROM project_reports WHERE application_id=? AND id=?',
                              (key, report_id)).fetchone()
        if not row:
            raise PageError(404, 'Фото в этом отчёте не найдено.')
        self.response(200, row['photo'], row['photo_type'])

    def reports_queue(self):
        self.require_role('organizer')
        rows = self.db.execute("""
            SELECT a.id,a.title,c.title AS contest,r.state,r.submitted_at FROM applications a
            JOIN contests c ON c.id=a.contest_id
            LEFT JOIN project_reports r ON r.id=(
                SELECT MAX(pr.id) FROM project_reports pr WHERE pr.application_id=a.id)
            WHERE c.organizer_id=? AND a.status='approved'
            ORDER BY CASE r.state WHEN 'pending' THEN 0 WHEN 'returned' THEN 1 WHEN 'accepted' THEN 3 ELSE 2 END,
                     r.submitted_at DESC, a.id DESC
        """, (self.user['id'],)).fetchall()
        content = ''.join(
            f'<tr><td><a href="/applications/{row["id"]}/report">{esc(row["title"])}</a></td>'
            f'<td>{esc(row["contest"])}</td><td>{REPORT_STATES.get(row["state"], "Ожидает отчёта")}</td>'
            f'<td>{moscow_time(row["submitted_at"])}</td></tr>'
            for row in rows
        )
        self.page('Отчёты проектов', '<h1>Отчёты проектов</h1><p>Результаты одобренных проектов по вашим конкурсам.</p>'
                  '<section class="table-wrap"><table><thead><tr><th>Проект</th><th>Конкурс</th>'
                  f'<th>Отчёт</th><th>Отправлен (МСК)</th></tr></thead><tbody>'
                  f'{content or "<tr><td colspan=4>Одобренных проектов пока нет.</td></tr>"}'
                  '</tbody></table></section>')


def main():
    parser = argparse.ArgumentParser(description='Локальный учебный стенд GrantDesk')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--db', type=Path, default=ROOT / 'data' / 'demo.sqlite3')
    args = parser.parse_args()
    initialize(args.db)
    handler = partial(Handler, db_path=args.db)
    with ThreadingHTTPServer(('127.0.0.1', args.port), handler) as server:
        print(f'GrantDesk: http://127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
