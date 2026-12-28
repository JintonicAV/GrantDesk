"""Настройки конкурса, оценочные листы, распределение фонда и сертификаты."""
import json
from dates import moscow_time
import re

from finance import FinanceError, esc, rub, text_value, integer

TRACKS = {'startup': 'Стартап / ИТ-проект', 'social': 'Социальный / Внутривузовский проект',
          'travel': 'Образовательный / Тревел-грант'}
MODES = {'detailed': 'Подробная смета', 'simple': 'Упрощенная смета', 'none': 'Без сметы'}
TEMPLATES = {
    'startup': ['Актуальность и новизна решения', 'Техническая реализуемость', 'Потенциал коммерциализации', 'Обоснованность сметы'],
    'social': ['Социальная значимость для вуза/города', 'Проработанность календарного плана',
               'Опыт команды и собственные ресурсы', 'Реалистичность и прозрачность бюджета'],
    'travel': ['Уровень мероприятия', 'Формат участия студента', 'Научный задел и успеваемость', 'Польза для имиджа вуза'],
}


def criteria_payload(raw):
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise FinanceError(422, 'Заполните критерии оценивания.')
    if not isinstance(data, list) or not 1 <= len(data) <= 10:
        raise FinanceError(422, 'Добавьте от одного до десяти критериев.')
    result = []
    for row in data:
        if not isinstance(row, dict):
            raise FinanceError(422, 'Проверьте критерии.')
        result.append((text_value(row.get('title'), 'Критерий', 2, 120),
                       integer(row.get('max_points'), 'Максимальный балл', 100)))
    if len({title.casefold() for title, _ in result}) != len(result):
        raise FinanceError(422, 'Названия критериев должны различаться.')
    return result


def grant_fields(profile, criteria):
    track = profile['track'] if profile else 'startup'
    mode = profile['finance_mode'] if profile else 'detailed'
    track_options = ''.join(f'<option value="{k}" {"selected" if k == track else ""}>{v}</option>' for k,v in TRACKS.items())
    mode_options = ''.join(f'<option value="{k}" {"selected" if k == mode else ""}>{v}</option>' for k,v in MODES.items())
    rows = json.dumps([dict(c) for c in criteria], ensure_ascii=False)
    templates = json.dumps(TEMPLATES, ensure_ascii=False)
    return (f'<div class="formrow"><label>Направление конкурса<select name="track">{track_options}</select></label>'
            f'<label>Режим финансового учёта<select name="finance_mode">{mode_options}</select></label></div>'
            f'<fieldset class="budget-editor" data-criteria-editor data-templates="{esc(templates)}">'
            '<legend>Критерии оценки заявок</legend>'
            '<p>Задайте критерии и наибольший допустимый балл по каждому.</p>'
            f'<input type="hidden" name="criteria" value="{esc(rows)}"><div data-criteria-rows></div>'
            '<template><div class="formrow criterion-row">'
            '<label>Название критерия<input data-criterion-title required minlength="2" maxlength="120"></label>'
            '<label>Максимальный балл<input data-criterion-max required type="number" min="1" max="100" value="10"></label>'
            '<div><button type="button" class="button secondary" data-remove-criterion>Удалить критерий</button></div>'
            '</div></template><div class="actions"><button type="button" class="button secondary" data-add-criterion>Добавить критерий</button>'
            '<button type="button" class="button secondary" data-fill-criteria>Подставить шаблон критериев</button></div></fieldset>')


class GrantRoutes:
    def grant_profile(self, contest_id):
        return self.db.execute('SELECT track,finance_mode FROM grant_profiles WHERE contest_id=?', (contest_id,)).fetchone()

    def criteria(self, contest_id):
        return self.db.execute('SELECT id,title,max_points FROM grant_criteria WHERE contest_id=? ORDER BY id',
                               (contest_id,)).fetchall()

    def store_grant_profile(self, key, track, mode, criteria, limit):
        self.db.execute('INSERT INTO grant_profiles VALUES (?,?,?) ON CONFLICT(contest_id) DO UPDATE SET '
                        'track=excluded.track,finance_mode=excluded.finance_mode', (key,track,mode))
        self.db.execute('DELETE FROM grant_criteria WHERE contest_id=?', (key,))
        self.db.executemany('INSERT INTO grant_criteria (contest_id,title,max_points) VALUES (?,?,?)',
                            [(key,title,points) for title,points in criteria])
        self.db.execute('DELETE FROM finance_policy WHERE contest_id=?', (key,))
        if mode in ('detailed', 'simple'):
            self.db.execute('INSERT INTO finance_policy VALUES (?,?)', (key,limit))

    def grant_settings_from_form(self, values):
        track, mode = values.get('track'), values.get('finance_mode')
        if track not in TRACKS or mode not in MODES:
            raise FinanceError(422, 'Выберите направление и режим финансового учёта.')
        limit = (integer(values.get('labor_limit'), 'Лимит оплаты труда', 100, 0)
                 if mode == 'detailed' and track != 'social' else 0 if track == 'social' else 100)
        return track, mode, criteria_payload(values.get('criteria', '')), limit

    def criteria_block(self, key):
        criteria = self.criteria(key)
        if not criteria:
            return ''
        rows = ''.join(f'<li>{esc(row["title"])} · до {row["max_points"]} б.</li>' for row in criteria)
        return f'<section class="panel finance-section"><h2>Критерии оценивания</h2><ul>{rows}</ul></section>'

    def score_sheet(self, entry):
        criteria = self.criteria(entry['contest_id'])
        if not criteria:
            return ''
        current = dict(self.db.execute('SELECT criterion_id,points FROM coordinator_scores WHERE application_id=?',
                                       (entry['id'],)))
        inputs = ''.join(
            f'<label>{esc(rule["title"])} (до {rule["max_points"]})<input type="number" name="score_{rule["id"]}" '
            f'min="0" max="{rule["max_points"]}" step="1" value="{current.get(rule["id"], "")}" required></label>'
            for rule in criteria)
        return (f'<section class="panel finance-section"><h2>Оценочный лист</h2><form class="form" data-score-sheet '
                f'action="/applications/{entry["id"]}/scores" method="post">{self.csrf()}{inputs}'
                f'<p>Итог <output>{sum(current.values())}</output> из {sum(rule["max_points"] for rule in criteria)}</p>'
                '<div><button class="button">Сохранить баллы</button></div></form></section>')

    def save_coordinator_scores(self, key, values):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE')
        entry = self.load_application(key)
        self.finance_ready_for_review(key)
        rules = self.criteria(entry['contest_id'])
        if entry['status'] != 'review' or not rules:
            raise FinanceError(409, 'Оценочный лист доступен на проверке.')
        parsed = [(key, rule['id'], integer(values.get(f'score_{rule["id"]}'), rule['title'], rule['max_points'], 0))
                  for rule in rules]
        self.db.executemany('INSERT INTO coordinator_scores VALUES (?,?,?) ON CONFLICT(application_id,criterion_id) '
                            'DO UPDATE SET points=excluded.points', parsed)
        self.touch_application(key)
        self.db.commit()
        self.redirect(f'/applications/{key}?notice=sheet_saved')

    def competition_ranking(self, key, apply=False, transport=None):
        self.require_role('organizer')
        self.db.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
        contest = self.load_contest(key)
        profile = self.grant_profile(key)
        settings = self.contest_settings(key)
        if contest['organizer_id'] != self.user['id'] or not profile or not settings:
            raise FinanceError(404, 'Рейтинг не найден.')
        rules = self.criteria(key)
        max_score = sum(rule['max_points'] for rule in rules)
        with_experts = self.uses_experts(settings)
        total = settings['total_budget']
        remaining = total - self.approved_total(key)
        rows = self.db.execute("""
            SELECT a.*, (SELECT SUM(s.points) FROM coordinator_scores s WHERE s.application_id=a.id) AS score,
              (SELECT COUNT(*) FROM coordinator_scores s WHERE s.application_id=a.id) AS scored,
              (SELECT COUNT(*) FROM expert_reviews r WHERE r.application_id=a.id AND r.submitted_at IS NOT NULL) AS experts,
              (SELECT v.state FROM budget_versions v WHERE v.application_id=a.id ORDER BY v.id DESC LIMIT 1) AS plan_state,
              (SELECT r.state FROM project_reports r WHERE r.application_id=a.id ORDER BY r.id DESC LIMIT 1) AS report_state
            FROM applications a WHERE a.contest_id=? ORDER BY score DESC, a.id
        """, (key,)).fetchall()
        choices = []
        winners = []
        for row in rows:
            if row['status'] != 'review':
                decision, color = self.application_state(row, row['report_state'], row['plan_state']), ''
            elif (row['scored'] != len(rules) or row['plan_state'] == 'returned'
                  or (with_experts and row['experts'] != 2)):
                decision, color = 'Ожидает проверки', ''
            elif row['amount'] <= remaining:
                remaining -= row['amount']
                decision, color = 'Рекомендован к победе', 'approved'
                winners.append(row['id'])
            else:
                decision, color = 'Недостаточно бюджета', 'closed'
            choices.append((row, decision, color))
        if apply:
            if not winners:
                raise FinanceError(409, 'Пока нет заявок, которые можно утвердить.')
            if transport.get('winners', '') != ','.join(map(str, winners)):
                raise FinanceError(409, 'Рейтинг изменился. Обновите страницу и заново подтвердите победителей.')
            for app_id in winners:
                self.finance_approved(app_id)
                self.db.execute("UPDATE applications SET status='approved',comment=? WHERE id=?",
                                ('Утверждено координатором по итогам рейтинга.', app_id))
                self.db.execute("INSERT INTO status_events (application_id,actor_id,status) VALUES (?,?,'approved')",
                                (app_id,self.user['id']))
                self.touch_application(app_id)
            self.db.commit()
            return self.redirect(f'/contests/{key}/distribution?notice=winners_saved')
        no_budget = profile['finance_mode'] == 'none'
        money_head = '' if no_budget else '<th>Запрошено</th>'
        entries = ''.join(
            f'<tr><td><a href="/applications/{row["id"]}">{esc(row["title"])}</a></td>'
            f'<td>{row["score"] if row["scored"] == len(rules) else "—"} / {max_score}</td>'
            + ('' if no_budget else f'<td>{rub(row["amount"])}</td>')
            + f'<td><span class="pill {color}">{esc(decision)}</span></td></tr>' for row,decision,color in choices)
        ids = ','.join(map(str,winners))
        action = (f'<form method="post" action="/contests/{key}/distribution">{self.csrf()}'
                  f'<input type="hidden" name="winners" value="{ids}"><button class="button">Утвердить победителей</button></form>'
                  if winners else '')
        budget = (f'<p>Общий фонд {rub(total)} · остаток после рекомендаций {rub(remaining)}</p>'
                  if not no_budget else '<p>Конкурс без сметы и распределения денежных средств.</p>')
        self.page('Рейтинг и распределение бюджета', f'<a class="back" href="/contests/{key}">← {esc(contest["title"])}</a>'
                  f'<h1>Рейтинг и распределение бюджета</h1>{budget}'
                  '<p>Порядок определяется баллами куратора. При равенстве выше заявка, поданная раньше.</p>'
                  f'<div class="table-wrap"><table><thead><tr><th>Заявка</th><th>Балл</th>{money_head}<th>Решение</th></tr></thead>'
                  f'<tbody>{entries}</tbody></table></div>{action}')

    def certificate(self, key):
        self.require_role('student')
        entry = self.load_application(key)
        report = self.latest_report(key)
        if not report or report['state'] != 'accepted' or entry['status'] != 'approved':
            raise FinanceError(404, 'Сертификат доступен после завершения проекта.')
        profile = self.grant_profile(entry['contest_id'])
        label = TRACKS[profile['track']] if profile else 'Студенческие инициативы'
        date_label = moscow_time(report['reviewed_at'], date_only=True)
        number = f'GD-{entry["contest_id"]:04d}-{key:06d}'
        amount = rub(entry['amount']) if entry['amount'] else 'финансирование не предусмотрено'
        self.page('Сертификат о реализации гранта',
                  f'<a class="back no-print" href="/applications/{key}">← Заявка</a>'
                  '<article class="certificate"><p class="certificate-brand">GrantDesk · Внутренние конкурсы</p>'
                  '<h1>Сертификат<br>о реализации грантового проекта</h1>'
                  f'<p>Подтверждается, что</p><p class="certificate-person">{esc(entry["student"])}</p>'
                  f'<p>реализовал(а) проект <strong>«{esc(entry["title"])}»</strong></p>'
                  f'<p>Конкурс «{esc(entry["contest"])}»</p><dl><div><dt>Направление</dt><dd>{label}</dd></div>'
                  f'<div><dt>Сумма</dt><dd>{amount}</dd></div><div><dt>Дата завершения</dt><dd>{date_label}</dd></div>'
                  f'<div><dt>Номер</dt><dd>{number}</dd></div></dl>'
                  '<p class="certificate-sign">Координатор конкурса ____________________</p>'
                  '<small>Сформировано в GrantDesk. Порядок заверения и использования документа определяет вуз.</small></article>'
                  '<button class="button no-print" type="button" data-print>Печать / Сохранить PDF</button>')
