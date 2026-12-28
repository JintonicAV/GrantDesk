"""Данные для демонстрации комиссии. Запуск python3 app/demo.py."""
import argparse
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from server import SEED_CONTEST_DESCRIPTIONS, SEED_PROJECT_SUMMARIES, connect, initialize, today
from grants import TEMPLATES

TITLE = 'Кампус инициатив'
DB = Path(__file__).parent / 'data' / 'defense-grants.sqlite3'


def prepare(path=DB):
    initialize(path)
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        accounts = dict(db.execute('SELECT login,id FROM users'))
        where = (accounts['organizer'], TITLE)
        if db.execute('SELECT 1 FROM contests WHERE organizer_id=? AND title=?', where).fetchone():
            return
        contest = db.execute(
            'INSERT INTO contests (organizer_id,title,description,deadline,budget) VALUES (?,?,?,?,?)',
            (*where, 'Внутренний конкурс студенческих инициатив. Два эксперта оценивают каждый проект.',
             str(today() + timedelta(days=14)), 50000)).lastrowid
        db.execute('INSERT INTO contest_review (contest_id,total_budget) VALUES (?,?)', (contest, 65000))
        projects = [
            ('student2', 'Навигация по кампусу', 'Обновим указатели и подготовим доступную карту корпусов.',
             48000, ((4,4,4), (4,4,4))),
            ('student', 'Станция раздельного сбора', 'Установим контейнеры и проведём месячный замер объёма вторсырья.',
             24000, ((5,4,4), None)),
        ]
        for login, title, summary, amount, grades in projects:
            entry = db.execute(
                "INSERT INTO applications (contest_id,student_id,title,summary,amount,status) VALUES (?,?,?,?,?,'review')",
                (contest, accounts[login], title, summary, amount)).lastrowid
            db.executemany('INSERT INTO status_events (application_id,actor_id,status) VALUES (?,?,?)',
                           [(entry, accounts[login], 'submitted'), (entry, accounts['organizer'], 'review')])
            for expert, result in zip(('expert','expert2'), grades):
                if result is None:
                    db.execute('INSERT INTO expert_reviews (application_id,expert_id) VALUES (?,?)',
                               (entry, accounts[expert]))
                else:
                    db.execute('INSERT INTO expert_reviews VALUES (?,?,?,?,?,CURRENT_TIMESTAMP)',
                               (entry, accounts[expert], *result))


def prepare_reporting(path):
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        accounts = dict(db.execute('SELECT login,id FROM users'))
        where = (accounts['organizer'], 'Результаты проектов')
        if db.execute('SELECT 1 FROM contests WHERE organizer_id=? AND title=?', where).fetchone():
            return
        contest = db.execute(
            'INSERT INTO contests (organizer_id,title,description,deadline,budget) VALUES (?,?,?,?,?)',
            (*where, SEED_CONTEST_DESCRIPTIONS[where[1]],
             str(today() - timedelta(days=1)), 35000)).lastrowid
        entry = db.execute(
            "INSERT INTO applications (contest_id,student_id,title,summary,amount,status,comment) "
            "VALUES (?,?,?,?,?,'approved',?)",
            (contest, accounts['student'], 'Зона обмена учебниками',
             'Установим полку для обмена учебниками и объясним студентам, как ею пользоваться.',
             18000, 'Проект поддержан. После реализации приложите фото результата.')).lastrowid
        db.executemany('INSERT INTO status_events (application_id,actor_id,status) VALUES (?,?,?)',
                       [(entry, accounts['student'], 'submitted'), (entry, accounts['organizer'], 'review'),
                        (entry, accounts['organizer'], 'approved')])


def prepare_advanced(path):
    examples = [
        ('Социальные проекты кампуса','social','detailed','Обмен учебными материалами','review'),
        ('Стартапы кампуса','startup','detailed','Лаборатория студенческих инициатив','approved'),
        ('Поездки на конференции','travel','simple','Поездка на конференцию','submitted'),
        ('Фестиваль полезных идей','social','none','День открытых мастерских','submitted'),
    ]
    with closing(connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        accounts = dict(db.execute('SELECT login,id FROM users'))
        for label, track,mode,project,status in examples:
            query = (accounts['organizer'],label)
            if db.execute('SELECT 1 FROM contests WHERE organizer_id=? AND title=?', query).fetchone():
                continue
            ceiling, total = (0, 0) if mode == 'none' else (100000, 100000)
            if label == 'Стартапы кампуса':
                total = 120000
            contest = db.execute('INSERT INTO contests (organizer_id,title,description,deadline,budget) VALUES (?,?,?,?,?)',
                                 (*query, SEED_CONTEST_DESCRIPTIONS[label],
                                  str(today()+timedelta(days=14)),ceiling)).lastrowid
            db.execute("INSERT INTO contest_review VALUES (?,?,'direct')",(contest,total))
            db.execute('INSERT INTO grant_profiles VALUES (?,?,?)',(contest,track,mode))
            criteria = [db.execute('INSERT INTO grant_criteria (contest_id,title,max_points) VALUES (?,?,10)',
                                   (contest,title)).lastrowid for title in TEMPLATES[track]]
            if mode != 'none':
                db.execute('INSERT INTO finance_policy VALUES (?,?)',(contest,0 if track=='social' else 30))
            plans = {
                'detailed': [('equipment','Контейнеры',1,40000,'Оборудование для учебного пространства.','https://example.org/catalog'),
                             ('supplies','Материалы',1,20000,'Материалы для серии открытых занятий.','https://example.org/materials')],
                'simple': [('other','Расходы по проекту',1,30000,'Поездка и участие в учебной конференции.','')],
                'none': [],
            }[mode]
            amount=sum(row[2]*row[3] for row in plans)
            app=db.execute('INSERT INTO applications (contest_id,student_id,title,summary,amount,status) VALUES (?,?,?,?,?,?)',
                           (contest,accounts['student'],project,SEED_PROJECT_SUMMARIES[project],amount,status)).lastrowid
            events=[(app,accounts['student'],'submitted')]
            if status in ('review','approved'):
                events.append((app,accounts['organizer'],'review'))
            if status == 'approved':
                events.append((app,accounts['organizer'],'approved'))
            db.executemany('INSERT INTO status_events (application_id,actor_id,status) VALUES (?,?,?)',events)
            if plans:
                version=db.execute('INSERT INTO budget_versions (application_id,state,reviewed_at) VALUES (?,?,?)',
                                   (app,'approved' if status=='approved' else 'review',str(today()) if status=='approved' else None)).lastrowid
                db.executemany('INSERT INTO budget_items (version_id,category,title,quantity,unit_price,justification,source_url) '
                               'VALUES (?,?,?,?,?,?,?)',[(version,*row) for row in plans])
            if status=='approved':
                db.executemany('INSERT INTO coordinator_scores VALUES (?,?,?)',[(app,key,9) for key in criteria])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Подготовка учебного конкурса')
    parser.add_argument('--db', type=Path, default=DB)
    args = parser.parse_args()
    prepare(args.db)
    prepare_reporting(args.db)
    prepare_advanced(args.db)
    print(f'Учебные конкурсы готовы в {args.db}')
