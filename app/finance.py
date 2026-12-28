"""Детальная смета, подтверждение расходов и контрольные точки."""
from datetime import date
from html import escape
import json
import re
from urllib.parse import urlsplit

from dates import moscow_time

CATEGORIES = {
    'equipment': 'Оборудование', 'services': 'Услуги',
    'supplies': 'Расходные материалы', 'labor': 'Оплата труда', 'other': 'Прочее',
}
BUDGET_STATES = {'review': 'На рассмотрении', 'returned': 'На доработке', 'approved': 'Утверждена'}
EXPENSE_STATES = {'pending': 'На проверке', 'accepted': 'Принят', 'returned': 'Возвращён'}


class FinanceError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def esc(value):
    return escape(str(value), quote=True)


def rub(amount):
    return f'{amount:,}'.replace(',', ' ') + ' ₽'


def text_value(value, name, minimum, maximum):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise FinanceError(422, f'«{name}»: от {minimum} до {maximum} символов.')
    return value.strip()


def integer(value, name, maximum, minimum=1):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,9}', value) or not minimum <= int(value) <= maximum:
        raise FinanceError(422, f'«{name}»: целое число от {minimum} до {maximum}.')
    return int(value)


def checked_url(value):
    link = text_value(value, 'Ссылка для подтверждения', 8, 300)
    try:
        parts = urlsplit(link)
        if parts.scheme in ('http', 'https') and parts.hostname and not parts.username and not parts.password:
            return link
    except ValueError:
        pass
    raise FinanceError(422, 'Используйте обычную ссылку http или https.')


def budget_change_values(raw):
    stored = json.loads(raw)
    if isinstance(stored, list):
        return dict(stored), {}
    return dict(stored['amounts']), dict(stored['links'])


def product_link(url, label):
    return f'<a href="{esc(url)}" rel="noreferrer">{label}</a>' if url else '—'


def parse_plan(raw, ceiling, labor_limit):
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        raise FinanceError(422, 'Добавьте строки сметы в форме.')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10:
        raise FinanceError(422, 'Укажите от 1 до 10 строк сметы.')
    parsed = []
    total = labor = 0
    for row in rows:
        if not isinstance(row, dict):
            raise FinanceError(422, 'Строка сметы заполнена неверно.')
        category = row.get('category')
        if not isinstance(category, str) or category not in CATEGORIES:
            raise FinanceError(422, 'Выберите категорию расхода.')
        title = text_value(row.get('title'), 'Наименование', 2, 100)
        quantity = integer(row.get('quantity'), 'Количество', 10000)
        unit_price = integer(row.get('unit_price'), 'Цена за единицу', 10000000)
        justification = text_value(row.get('justification'), 'Обоснование расхода', 5, 400)
        link = checked_url(row.get('source_url'))
        parsed.append((category, title, quantity, unit_price, justification, link))
        total += quantity * unit_price
        if category == 'labor':
            labor += quantity * unit_price
    if total > ceiling:
        raise FinanceError(422, 'Сумма сметы превышает лимит заявки.')
    if labor * 100 > total * labor_limit:
        raise FinanceError(422, f'Доля оплаты труда превышает {labor_limit}%.')
    return parsed, total


def budget_row(row=None, allow_labor=True):
    row = dict(row) if row is not None else {}
    categories = ''.join(
        f'<option value="{code}" {"selected" if row.get("category") == code else ""}>{name}</option>'
        for code, name in CATEGORIES.items() if allow_labor or code != 'labor'
    )
    return f'''<div class="budget-row" data-budget-row>
      <label>Категория<select data-budget-value="category">{categories}</select></label>
      <label>Наименование<input data-budget-value="title" minlength="2" maxlength="100" required value="{esc(row.get("title",""))}"></label>
      <label>Количество<input data-budget-value="quantity" type="number" min="1" max="10000" value="{esc(row.get("quantity",1))}" required></label>
      <label>Цена за единицу, ₽<input data-budget-value="unit_price" type="number" min="1" max="10000000" value="{esc(row.get("unit_price",""))}" required></label>
      <label class="budget-wide">Обоснование<textarea data-budget-value="justification" minlength="5" maxlength="400" required>{esc(row.get("justification",""))}</textarea></label>
      <label class="budget-wide">Ссылка на цену<input data-budget-value="source_url" type="url" maxlength="300" required value="{esc(row.get("source_url",""))}"></label>
      <div>По строке<output data-budget-subtotal>0 ₽</output></div><div><button type="button" class="button secondary" data-remove-budget>Удалить строку</button></div>
    </div>'''


def budget_editor(ceiling, labor_limit, records=(), allow_labor=True):
    empty = budget_row(allow_labor=allow_labor)
    rows = ''.join(budget_row(row, allow_labor) for row in records) if records else empty
    return f'''<fieldset class="budget-editor" data-budget-editor data-ceiling="{ceiling}" data-labor-limit="{labor_limit}">
      <legend>Плановая смета</legend><p>Лимит заявки {rub(ceiling)}. Оплата труда до {labor_limit}% от сметы.</p>
      <div data-budget-rows>{rows}</div><template>{empty}</template>
      <button type="button" class="button secondary" data-add-budget>Добавить строку</button>
      <div class="budget-meter"><strong>Всего <output data-budget-total>0 ₽</output></strong>
      <span>Оплата труда <output data-labor-value>0%</output> / лимит {labor_limit}%</span>
      <progress max="100" value="0" aria-label="Доля оплаты труда"></progress>
      <p data-budget-message role="status"></p></div><input type="hidden" name="budget_rows">
      <noscript><p>Для заполнения строк включите JavaScript в браузере.</p></noscript></fieldset>'''


def plan_table(items, document=False):
    note_title = 'Обоснование и источник'
    entries = []
    for item in items:
        comment = (f'<p><strong>Замечание:</strong> {esc(item["reviewer_note"])}</p>'
                   if item['reviewer_note'] and not document else '')
        source = esc(item['source_url'])
        reference = f' · <a href="{source}" rel="noreferrer">{source}</a>' if source else ''
        entries.append(f'<tr><td>{CATEGORIES[item["category"]]}</td><td>{esc(item["title"])}</td>'
                       f'<td>{item["quantity"]}</td><td>{rub(item["unit_price"])}</td>'
                       f'<td>{rub(item["quantity"] * item["unit_price"])}</td>'
                       f'<td>{esc(item["justification"])}{reference}{comment}</td></tr>')
    return ('<div class="table-wrap finance-print"><table><thead><tr><th>Категория</th><th>Статья</th>'
            f'<th>Кол-во</th><th>Цена</th><th>План</th><th>{note_title}</th></tr></thead><tbody>'
            + ''.join(entries) + '</tbody></table></div>')


class FinanceRoutes:
    def finance_policy(self, contest_id):
        row = self.db.execute('SELECT labor_limit FROM finance_policy WHERE contest_id=?', (contest_id,)).fetchone()
        return row[0] if row else None

    def latest_budget(self, key):
        return self.db.execute('SELECT * FROM budget_versions WHERE application_id=? ORDER BY id DESC LIMIT 1',
                               (key,)).fetchone()

    def budget_items(self, version_id):
        return self.db.execute('SELECT * FROM budget_items WHERE version_id=? ORDER BY id', (version_id,)).fetchall()

    def insert_budget(self, key, rows):
        version = self.db.execute('INSERT INTO budget_versions (application_id) VALUES (?)', (key,)).lastrowid
        self.db.executemany('INSERT INTO budget_items (version_id,category,title,quantity,unit_price,justification,source_url) '
                            'VALUES (?,?,?,?,?,?,?)', [(version, *row) for row in rows])

    def finance_entry(self, key):
        entry = self.load_application(key)
        latest = self.latest_budget(key)
        if latest is None:
            raise FinanceError(404, 'Для этой заявки плановая смета не подавалась.')
        return entry, latest

    def finance_ready_for_review(self, key):
        budget = self.latest_budget(key)
        if budget and budget['state'] == 'returned':
            raise FinanceError(409, 'Дождитесь исправленной сметы.')

    def finance_approved(self, key):
        budget = self.latest_budget(key)
        if budget:
            self.finance_ready_for_review(key)
            self.db.execute("UPDATE budget_versions SET state='approved',reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
                            (budget['id'],))

    def finance_card(self, key):
        entry, latest = self.finance_entry(key)
        items = self.budget_items(latest['id'])
        student = self.user['role'] == 'student'
        base = f'/applications/{key}/finance'
        notice = f'<p class="notice">{esc(latest["note"])}</p>' if latest['note'] else ''
        actions = ''
        if latest['state'] == 'returned' and student:
            contest = self.load_contest(entry['contest_id'])
            profile = self.grant_profile(contest['id'])
            if profile and profile['finance_mode'] == 'simple':
                editor = (f'<label>Запрашиваемая сумма, ₽<input name="amount" type="number" min="1" '
                          f'max="{contest["budget"]}" value="{entry["amount"]}" required></label>'
                          f'<label>Обоснование<textarea name="justification" minlength="5" '
                          f'maxlength="400" required>{esc(items[0]["justification"])}</textarea></label>')
                button = ''
            else:
                editor = budget_editor(contest['budget'], self.finance_policy(contest['id']), items,
                                       allow_labor=not (profile and profile['track'] == 'social'))
                button = 'disabled'
            actions = (f'<section class="panel finance-section"><h2>Исправить смету</h2>'
                       f'<form class="form" action="{base}/revise" method="post">{self.csrf()}{editor}'
                       f'<input type="hidden" name="version" value="{latest["id"]}">'
                       f'<div><button class="button" type="submit" {button}>Отправить смету повторно</button></div></form></section>')
        if not student and latest['state'] == 'review' and entry['status'] in ('submitted', 'review'):
            options = ''.join(f'<option value="{item["id"]}">{esc(item["title"])}</option>' for item in items)
            actions = (f'<details class="panel finance-section"><summary>Вернуть смету на доработку</summary>'
                       f'<form class="form" action="{base}/return" method="post">{self.csrf()}'
                       f'<input type="hidden" name="version" value="{latest["id"]}">'
                       f'<label>Позиция<select name="item"><option value="">Вся смета</option>{options}</select></label>'
                       '<label>Что исправить<textarea name="note" required minlength="5" maxlength="500"></textarea></label>'
                       '<div><button class="button secondary">Вернуть смету</button></div></form></details>')
        previous = self.db.execute("SELECT id,state,note FROM budget_versions WHERE application_id=? AND id<>? ORDER BY id DESC",
                                   (key, latest['id'])).fetchall()
        history = ''
        for version in previous:
            older = plan_table(self.budget_items(version['id']))
            history += (f'<details class="finance-section"><summary>Предыдущая смета №{version["id"]} · '
                        f'{BUDGET_STATES[version["state"]]}</summary><p>{esc(version["note"])}</p>{older}</details>')
        funded = entry['status'] == 'approved' and latest['state'] == 'approved'
        exports = (f'<div class="actions"><a class="button" href="{base}/pdf">Скачать утверждённую смету PDF</a>'
                   f'<a class="button secondary" href="{base}/print">Версия для печати</a></div>') if funded else ''
        execution = (self.execution_panel(key, items, student) + self.change_controls(entry, latest, items, student) + self.milestone_panel(key, student)) if funded else ''
        self.page('Смета и расходы', f'<a class="back" href="/applications/{key}">← Заявка</a>'
                  f'<div class="heading"><div><h1>Смета и расходы</h1><p>{esc(entry["title"])} · {esc(entry["contest"])}</p>'
                  f'</div><span class="pill">{BUDGET_STATES[latest["state"]]}</span></div>{notice}{exports}'
                  f'{plan_table(items)}<p><strong>Итого по смете: {rub(sum(i["quantity"] * i["unit_price"] for i in items))}</strong></p>'
                  f'{actions}{execution}{history}')

    def revise_budget(self, key, values):
        self.require_role('student')
        self.db.execute('BEGIN IMMEDIATE')
        entry, latest = self.finance_entry(key)
        if latest['state'] != 'returned' or values.get('version') != str(latest['id']):
            raise FinanceError(409, 'Форма устарела. Откройте актуальную версию сметы.')
        contest = self.load_contest(entry['contest_id'])
        profile = self.grant_profile(contest['id'])
        if profile and profile['finance_mode'] == 'simple':
            total = integer(values.get('amount'), 'Запрашиваемая сумма', contest['budget'])
            note = text_value(values.get('justification'), 'Обоснование', 5, 400)
            rows = [('other', 'Расходы по проекту', 1, total, note, '')]
        else:
            rows, total = parse_plan(values.get('budget_rows', ''), contest['budget'], self.finance_policy(contest['id']))
        self.insert_budget(key, rows)
        self.db.execute('UPDATE applications SET amount=? WHERE id=?', (total, key))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance?notice=budget_updated')

    def return_budget(self, key, values):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE')
        entry, latest = self.finance_entry(key)
        if entry['status'] not in ('submitted', 'review') or latest['state'] != 'review' or values.get('version') != str(latest['id']):
            raise FinanceError(409, 'Нельзя вернуть эту версию сметы.')
        note = text_value(values.get('note'), 'Что исправить', 5, 500)
        item_id = values.get('item', '')
        if item_id:
            line = self.db.execute('UPDATE budget_items SET reviewer_note=? WHERE version_id=? AND id=?',
                                   (note, latest['id'], integer(item_id, 'Позиция', 999999999)))
            if line.rowcount != 1:
                raise FinanceError(422, 'Выберите позицию текущей версии сметы.')
        old_scores = self.db.execute('SELECT * FROM expert_reviews WHERE application_id=? AND submitted_at IS NOT NULL',
                                     (key,)).fetchall()
        self.db.execute("UPDATE budget_versions SET state='returned',note=?,previous_scores=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=?",
                        (note, json.dumps([dict(score) for score in old_scores]), latest['id']))
        self.db.execute('DELETE FROM coordinator_scores WHERE application_id=?', (key,))
        self.db.execute('UPDATE expert_reviews SET impact=NULL,feasibility=NULL,budget_score=NULL,submitted_at=NULL '
                        'WHERE application_id=?', (key,))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance?notice=budget_returned')

    def funded_finance(self, key):
        entry, version = self.finance_entry(key)
        if entry['status'] != 'approved' or version['state'] != 'approved':
            raise FinanceError(404, 'Раздел доступен после утверждения сметы.')
        return entry, version

    def pending_budget_change(self, key):
        return self.db.execute("SELECT * FROM budget_changes WHERE application_id=? AND state='pending'",
                               (key,)).fetchone()

    def change_controls(self, entry, version, items, student):
        key = entry['id']
        base = f'/applications/{key}/finance/change'
        latest = self.db.execute('SELECT * FROM budget_changes WHERE application_id=? ORDER BY id DESC LIMIT 1',
                                 (key,)).fetchone()
        if latest and latest['state'] == 'pending':
            amounts, links = budget_change_values(latest['proposal'])
            comparison = ''.join(f'<tr><td>{esc(item["title"])}</td>'
                                 f'<td>{rub(item["quantity"] * item["unit_price"])}</td>'
                                 f'<td>{rub(amounts[item["id"]])}</td>'
                                 f'<td>{product_link(item["source_url"], "Прежняя ссылка")}</td>'
                                 f'<td>{product_link(links.get(item["id"]), "Новая ссылка на товар")}</td></tr>'
                                 for item in items)
            controls = ''
            if not student:
                controls = (f'<form class="form" action="{base}/decision" method="post">{self.csrf()}'
                            f'<input name="request_id" type="hidden" value="{latest["id"]}">'
                            '<label>Комментарий к решению<input name="note" maxlength="300"></label>'
                            '<div class="actions"><button class="button" value="accepted" name="state">Утвердить новую смету</button>'
                            '<button class="button secondary" value="rejected" name="state">Отклонить изменения</button></div></form>')
            return (f'<section class="panel finance-section" id="budget-change"><h2>Запрос на изменение сметы</h2>'
                    f'<p>{esc(latest["reason"])}</p><div class="table-wrap"><table><thead>'
                    f'<tr><th>Статья</th><th>Было</th><th>Стало</th><th>Прежний товар</th>'
                    f'<th>Предлагаемый товар</th></tr></thead><tbody>{comparison}</tbody>'
                    f'</table></div>{controls}</section>')
        note = ''
        if latest:
            label = 'Утверждено' if latest['state'] == 'accepted' else 'Отклонено'
            note = f'<p>{label} · {esc(latest["feedback"])}</p>'
        if not student or not self.project_open(key):
            return f'<section class="finance-section">{note}</section>'
        fields = ''.join(f'<div class="formrow"><label>{esc(item["title"])} · сейчас {rub(item["quantity"] * item["unit_price"])}'
                         f'<input type="number" min="1" max="{entry["amount"]}" step="1" name="item_{item["id"]}" '
                         f'value="{item["quantity"] * item["unit_price"]}" required></label>'
                         f'<label>Новая ссылка на товар · {esc(item["title"])}'
                         f'<input type="url" name="source_{item["id"]}" maxlength="300"></label></div>' for item in items)
        return (f'<section class="panel finance-section" id="budget-change"><h2>Изменение сметы</h2>{note}'
                f'<details open><summary>Запросить изменение сметы</summary><p>Общий лимит гранта {rub(entry["amount"])}.</p>'
                f'<form class="form" method="post" action="{base}">{self.csrf()}'
                f'<input type="hidden" name="version" value="{version["id"]}">{fields}'
                '<label>Причина изменения<textarea name="reason" minlength="5" maxlength="500" required></textarea></label>'
                '<div><button class="button secondary">Отправить на согласование</button></div></form></details></section>')

    def validate_proposal(self, entry, items, proposal):
        if sum(proposal.values()) > entry['amount']:
            raise FinanceError(422, 'Новая смета превышает ранее одобренную сумму гранта.')
        total = sum(proposal.values())
        labor = sum(proposal[item['id']] for item in items if item['category'] == 'labor')
        limit = self.finance_policy(entry['contest_id'])
        if limit is not None and labor * 100 > total * limit:
            raise FinanceError(422, f'Доля оплаты труда превышает {limit}%.')
        for item in items:
            reserved = self.db.execute("SELECT COALESCE(SUM(amount),0) FROM expense_receipts "
                                       "WHERE item_id=? AND state<>'returned'", (item['id'],)).fetchone()[0]
            if proposal[item['id']] < reserved:
                raise FinanceError(422, f'По статье «{item["title"]}» уже внесены документы на {rub(reserved)}.')

    def request_budget_change(self, key, values):
        self.require_role('student')
        self.db.execute('BEGIN IMMEDIATE')
        entry, version = self.funded_finance(key)
        if not self.project_open(key):
            raise FinanceError(409, 'Проект завершён.')
        if values.get('version') != str(version['id']) or self.pending_budget_change(key):
            raise FinanceError(409, 'Смета изменилась или запрос уже на согласовании.')
        items = self.budget_items(version['id'])
        proposal = {item['id']: integer(values.get(f'item_{item["id"]}'), item['title'], entry['amount']) for item in items}
        links = {}
        for item in items:
            url = values.get(f'source_{item["id"]}', '').strip()
            if url and url != item['source_url']:
                links[item['id']] = checked_url(url)
        self.validate_proposal(entry, items, proposal)
        if not links and all(proposal[item['id']] == item['quantity'] * item['unit_price'] for item in items):
            raise FinanceError(422, 'Измените сумму или ссылку на товар хотя бы в одной статье.')
        reason = text_value(values.get('reason'), 'Причина изменения', 5, 500)
        self.db.execute('INSERT INTO budget_changes (application_id,version_id,proposal,reason) VALUES (?,?,?,?)',
                        (key, version['id'], json.dumps({'amounts': list(proposal.items()), 'links': list(links.items())}), reason))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance#budget-change')

    def decide_budget_change(self, key, values):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE')
        entry, version = self.funded_finance(key)
        if not self.project_open(key):
            raise FinanceError(409, 'Проект завершён.')
        change = self.pending_budget_change(key)
        if not change or values.get('request_id') != str(change['id']) or change['version_id'] != version['id']:
            raise FinanceError(409, 'Запрос уже рассмотрен или смета изменилась.')
        state = values.get('state')
        if state not in ('accepted','rejected'):
            raise FinanceError(422, 'Выберите решение.')
        note = text_value(values.get('note',''), 'Комментарий', 0, 300)
        if state == 'accepted':
            items = self.budget_items(version['id'])
            proposal, links = budget_change_values(change['proposal'])
            self.validate_proposal(entry, items, proposal)
            new = self.db.execute("INSERT INTO budget_versions (application_id,state,reviewed_at) "
                                  "VALUES (?,'approved',CURRENT_TIMESTAMP)", (key,)).lastrowid
            for item in items:
                value = proposal[item['id']]
                quantity = item['quantity'] if value % item['quantity'] == 0 else 1
                target = self.db.execute('INSERT INTO budget_items (version_id,category,title,quantity,unit_price,justification,source_url) '
                                         'VALUES (?,?,?,?,?,?,?)',
                                         (new,item['category'],item['title'],quantity,value // quantity,
                                          item['justification'], links.get(item['id'], item['source_url']))).lastrowid
                self.db.execute('UPDATE expense_receipts SET item_id=? WHERE item_id=?', (target,item['id']))
        self.db.execute('UPDATE budget_changes SET state=?,feedback=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=?',
                        (state,note,change['id']))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance#budget-change')

    def project_open(self, key):
        report = self.latest_report(key)
        return not report or report['state'] != 'accepted'

    def execution_panel(self, key, items, student):
        receipts = self.db.execute('SELECT r.id,r.item_id,r.amount,r.state,r.note,l.url FROM expense_receipts r '
                                   'JOIN budget_items i ON i.id=r.item_id '
                                   'LEFT JOIN expense_receipt_links l ON l.receipt_id=r.id '
                                   'WHERE i.version_id=? ORDER BY r.id',
                                   (items[0]['version_id'],)).fetchall()
        accepted = sum(row['amount'] for row in receipts if row['state'] == 'accepted')
        pending = sum(row['amount'] for row in receipts if row['state'] == 'pending')
        total = sum(row['quantity'] * row['unit_price'] for row in items)
        base = f'/applications/{key}/finance'
        details = []
        for item in items:
            cap = item['unit_price'] * item['quantity']
            relevant = [row for row in receipts if row['item_id'] == item['id']]
            shown = []
            remaining = cap - sum(row['amount'] for row in relevant if row['state'] != 'returned')
            for row in relevant:
                review = ''
                if not student and row['state'] == 'pending' and self.project_open(key):
                    review = (f'<form class="form" action="{base}/receipt/{row["id"]}/check" method="post">{self.csrf()}'
                              f'<label>Замечание к документу №{row["id"]}<input name="note" maxlength="300"></label>'
                              '<div class="actions"><button class="button" name="state" value="accepted">Принять документ</button>'
                              '<button class="button secondary" name="state" value="returned">Вернуть документ</button></div></form>')
                note = ' · ' + esc(row['note']) if row['note'] else ''
                url = esc(row['url']) if row['url'] else f'{base}/receipt/{row["id"]}'
                shown.append(f'<li><a href="{url}" rel="noreferrer">Документ №{row["id"]}</a> · {rub(row["amount"])} · '
                             f'{EXPENSE_STATES[row["state"]]}{note}{review}</li>')
            form = ''
            if student and self.project_open(key):
                form = (f'<form class="form" action="{base}/spending" method="post" enctype="multipart/form-data">{self.csrf()}'
                        f'<input type="hidden" name="item" value="{item["id"]}">'
                        f'<label>Сумма документа, ₽<input type="number" name="amount" min="1" max="10000000" required></label>'
                        '<p>Загрузите файл до 5 МБ или укажите ссылку на документ.</p>'
                        '<label>Подтверждающий документ<input type="file" name="document" accept=".jpg,.jpeg,.png,.pdf"></label>'
                        '<label>Ссылка на документ<input type="url" name="document_link" maxlength="300"></label>'
                        '<div><button class="button">Добавить документ</button></div></form>')
            details.append(f'<details class="panel finance-section"><summary>{esc(item["title"])} · план {rub(cap)}</summary>'
                           f'<ul>{"".join(shown)}</ul>{form}</details>')
        cards = [('Утверждено', total), ('Принятые расходы', accepted), ('На проверке', pending),
                 ('Остаток по принятым', total-accepted)]
        numbers = ''.join(f'<div class="stat"><span>{label}</span><strong>{rub(value)}</strong></div>' for label, value in cards)
        return (f'<section class="finance-section"><h2>План / Факт</h2><div class="stats">{numbers}</div>'
                f'<div class="budget-meter"><label>Подтверждено документами'
                f'<progress value="{accepted}" max="{total}"></progress></label></div>'
                f'<p>Свободно с учётом документов на проверке: {rub(total-accepted-pending)}.</p>'
                + ''.join(details) + '</section>')

    def submit_spending(self, key):
        self.require_role('student')
        self.funded_finance(key)
        values, data = self.multipart_fields('document', {'csrf', 'item', 'amount', 'document_link'}, optional=True)
        self.verify_csrf(values)
        item_id = integer(values.get('item'), 'Статья сметы', 999999999)
        amount = integer(values.get('amount'), 'Сумма документа', 10000000)
        raw_link = values.get('document_link', '').strip()
        if bool(raw_link) == bool(data):
            raise FinanceError(422, 'Приложите один файл или укажите ссылку на документ.')
        link = checked_url(raw_link) if raw_link else None
        if link or (data.startswith(b'%PDF-') and data.rstrip().endswith(b'%%EOF')):
            kind = 'application/pdf'
        else:
            kind = self.image_kind(data)
        self.db.execute('BEGIN IMMEDIATE')
        _, version = self.funded_finance(key)
        if not self.project_open(key):
            raise FinanceError(409, 'Проект завершён.')
        item = self.db.execute('SELECT * FROM budget_items WHERE id=? AND version_id=?', (item_id, version['id'])).fetchone()
        if not item:
            raise FinanceError(404, 'Позиция не найдена в утверждённой смете.')
        used = self.db.execute("SELECT COALESCE(SUM(amount),0) FROM expense_receipts "
                               "WHERE item_id=? AND state<>'returned'", (item_id,)).fetchone()[0]
        exceeding = used + amount - item['quantity'] * item['unit_price']
        if exceeding > 0:
            return self.page('Превышен лимит', f'<h1>Превышен лимит по смете</h1>'
                             f'<p>Сумма чека превышает утвержденную по смете на {rub(exceeding)} '
                             'с учётом уже внесённых документов. Отправьте изменение сметы на согласование куратору.</p>'
                             f'<div class="actions"><a class="button" href="/applications/{key}/finance#budget-change">'
                             'Запросить изменение сметы</a></div>', status=409)
        receipt_id = self.db.execute('INSERT INTO expense_receipts (item_id,amount,document_type,document) VALUES (?,?,?,?)',
                                     (item_id, amount, kind, data or b'')).lastrowid
        if link:
            self.db.execute('INSERT INTO expense_receipt_links (receipt_id,url) VALUES (?,?)', (receipt_id, link))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance?notice=receipt_sent')

    def receipt_record(self, key, receipt_id, include_blob=False):
        _, version = self.funded_finance(key)
        fields = 'r.state,r.document_type,r.document' if include_blob else 'r.state'
        row = self.db.execute(f'SELECT {fields} FROM expense_receipts r JOIN budget_items i ON i.id=r.item_id '
                              'WHERE r.id=? AND i.version_id=?', (receipt_id, version['id'])).fetchone()
        if not row:
            raise FinanceError(404, 'Документ не найден.')
        return row

    def get_receipt(self, key, receipt_id):
        row = self.receipt_record(key, receipt_id, include_blob=True)
        if not row['document']:
            raise FinanceError(404, 'Вложение доступно по ссылке в карточке сметы.')
        suffix = {'application/pdf': 'pdf', 'image/jpeg': 'jpg', 'image/png': 'png'}[row['document_type']]
        self.response(200, row['document'], row['document_type'],
                      [('Content-Disposition', f'attachment; filename="receipt-{receipt_id}.{suffix}"')])

    def check_receipt(self, key, receipt_id, values):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE')
        row = self.receipt_record(key, receipt_id)
        if row['state'] != 'pending':
            raise FinanceError(409, 'Документ уже рассмотрен.')
        state = values.get('state')
        if state not in ('accepted', 'returned'):
            raise FinanceError(422, 'Выберите решение по документу.')
        note = text_value(values.get('note', ''), 'Замечание', 5 if state == 'returned' else 0, 300)
        self.db.execute('UPDATE expense_receipts SET state=?,note=? WHERE id=?', (state, note, receipt_id))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance?notice=receipt_checked')

    def milestone_panel(self, key, student):
        rows = self.db.execute('SELECT * FROM milestones WHERE application_id=? ORDER BY due,id', (key,)).fetchall()
        base = f'/applications/{key}/finance/milestone'
        cards = []
        for row in rows:
            status = ('Принята' if row['accepted_at'] else 'На проверке' if row['submitted_at']
                      else 'Срок прошёл' if date.fromisoformat(row['due']) < self.today_date() else 'В работе')
            result = ''
            if row['submitted_at']:
                url = esc(row['evidence_url'])
                link = f' · <a href="{url}" rel="noreferrer">Подтверждение</a>' if url else ''
                result = f'<p>{esc(row["result"])}{link}</p>'
            form = ''
            if student and not row['submitted_at']:
                form = (f'<form class="form" action="{base}/{row["id"]}/submit" method="post">{self.csrf()}'
                        '<label>Что выполнено и какой показатель достигнут<textarea name="result" required minlength="5" maxlength="1000"></textarea></label>'
                        '<label>Ссылка на подтверждение<input name="link" type="url" maxlength="300"></label>'
                        '<div><button class="button">Сдать контрольную точку</button></div></form>')
            elif not student and row['submitted_at'] and not row['accepted_at']:
                form = (f'<form action="{base}/{row["id"]}/accept" method="post">{self.csrf()}'
                        '<button class="button">Принять контрольную точку</button></form>')
            cards.append(f'<section class="panel finance-section"><h3>{esc(row["title"])}</h3>'
                         f'<p><strong>{status}</strong> · срок {esc(row["due"])}</p>'
                         f'<p>Ожидаемый результат: {esc(row["expected"])}</p>{result}{form}</section>')
        if not student and len(rows) < 10 and self.project_open(key):
            cards.append(f'<details class="panel finance-section"><summary>Добавить контрольную точку</summary>'
                         f'<form class="form" action="{base}" method="post">{self.csrf()}'
                         '<label>Название<input name="title" maxlength="100" required></label>'
                         f'<label>Срок<input name="due" type="date" min="{self.today_date()}" required></label>'
                         '<label>Ожидаемый результат или показатель<textarea name="expected" required maxlength="500"></textarea></label>'
                         '<div><button class="button">Добавить точку</button></div></form></details>')
        return '<h2>Календарный план</h2>' + (''.join(cards) or '<p>Контрольные точки пока не назначены.</p>')

    def add_milestone(self, key, values):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE')
        self.funded_finance(key)
        if not self.project_open(key):
            raise FinanceError(409, 'Проект завершён.')
        if self.db.execute('SELECT COUNT(*) FROM milestones WHERE application_id=?', (key,)).fetchone()[0] >= 10:
            raise FinanceError(409, 'Доступно до десяти контрольных точек на проект.')
        title = text_value(values.get('title'), 'Название', 3, 100)
        expected = text_value(values.get('expected'), 'Ожидаемый результат', 5, 500)
        raw_date = values.get('due', '')
        try:
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', raw_date):
                raise ValueError()
            due = date.fromisoformat(raw_date)
        except ValueError:
            raise FinanceError(422, 'Укажите дату контрольной точки.')
        if due < self.today_date():
            raise FinanceError(422, 'Выберите дату не раньше текущей.')
        self.db.execute('INSERT INTO milestones (application_id,title,due,expected) VALUES (?,?,?,?)',
                        (key, title, str(due), expected))
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance')

    def update_milestone(self, key, milestone_id, action, values):
        self.require_role('student' if action == 'submit' else 'organizer')
        self.db.execute('BEGIN IMMEDIATE')
        self.funded_finance(key)
        row = self.db.execute('SELECT * FROM milestones WHERE id=? AND application_id=?', (milestone_id,key)).fetchone()
        if not row:
            raise FinanceError(404, 'Контрольная точка не найдена.')
        if action == 'submit' and not row['submitted_at']:
            result = text_value(values.get('result'), 'Что выполнено', 5, 1000)
            link = checked_url(values['link']) if values.get('link') else ''
            self.db.execute('UPDATE milestones SET result=?,evidence_url=?,submitted_at=CURRENT_TIMESTAMP WHERE id=?',
                            (result, link, milestone_id))
        elif action == 'accept' and row['submitted_at'] and not row['accepted_at']:
            self.db.execute('UPDATE milestones SET accepted_at=CURRENT_TIMESTAMP WHERE id=?', (milestone_id,))
        else:
            raise FinanceError(409, 'Эта контрольная точка уже обработана или ещё не сдана.')
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}/finance')

    def budget_document(self, key, pdf):
        entry, version = self.funded_finance(key)
        items = self.budget_items(version['id'])
        if pdf:
            try:
                from budget_pdf import render_pdf
                data = render_pdf(entry, version, items)
            except ImportError:
                raise FinanceError(503, 'Для PDF установите зависимости из requirements.txt или откройте версию для печати.')
            return self.response(200, data, 'application/pdf',
                                 [('Content-Disposition', f'attachment; filename="grantdesk-budget-{key}.pdf"')])
        self.page('Утверждённая смета', '<section class="finance-print"><h1>Утверждённая смета</h1>'
                  f'<p>Конкурс: {esc(entry["contest"])}</p><p>Проект: {esc(entry["title"])}</p>'
                  f'<p>Заявка №{key} · Версия №{version["id"]} · Утверждена {moscow_time(version["reviewed_at"])}</p>'
                  f'{plan_table(items, document=True)}<p>Итого: {rub(sum(i["quantity"] * i["unit_price"] for i in items))}</p>'
                  '<p>Координатор ____________________ Участник ____________________</p>'
                  '<p>Выгрузка из GrantDesk для внутреннего согласования.</p></section>'
                  '<button class="button no-print" type="button" data-print>Печать / Сохранить PDF</button>')
