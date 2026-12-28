"""Приёмочные проверки через HTTP на отдельной временной базе."""
from base64 import b64decode
from datetime import timedelta
from html import unescape
from http.cookiejar import CookieJar
from pathlib import Path
import json
import re
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

from dates import moscow_time
from server import today


class Browser:
    def __init__(self, base):
        self.base = base
        self.http = build_opener(HTTPCookieProcessor(CookieJar()))

    def request(self, path, values=None, status=200, *, content_type=None, binary=False):
        data = values if content_type or values is None else urlencode(values).encode()
        headers = {'Content-Type': content_type} if content_type else {}
        request = Request(self.base + path, data=data, headers=headers)
        try:
            response = self.http.open(request, timeout=8)
        except HTTPError as exc:
            response = exc
        with response:
            payload = response.read()
            result = payload if binary else payload.decode()
            assert response.code == status, (path, response.code, status, result[:250])
            return urlsplit(response.geturl()).path, result

    def csrf(self, path='/'):
        _, html = self.request(path)
        match = re.search(r'name="csrf" value="([^"]+)"', html)
        assert match, path
        return unescape(match[1])

    def login(self, name):
        self.request('/login', {'login': name, 'password': '1234', 'csrf': self.csrf('/login')})


def run_server(db):
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name('server.py')), '--port', '0', '--db', str(db)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    assert process.stdout is not None
    line = process.stdout.readline().strip()
    if not line.startswith('GrantDesk: '):
        process.wait(timeout=10)
        raise RuntimeError(f'Сервер не запустился, код {process.returncode}')
    return process, line.split(' ', 1)[1]


def stop(process):
    process.terminate()
    process.wait(timeout=10)
    if process.stdout:
        process.stdout.close()


def check(label):
    print(label + ' — ПРОЙДЕН', flush=True)


def verify(db):
    process, base = run_server(db)
    try:
        guest, owner, student, other_student, other_owner = [Browser(base) for _ in range(5)]
        guest.request('/my', status=401)
        guest.request('/login', {'login': 'student', 'password': 'wrong', 'csrf': guest.csrf('/login')}, status=401)
        guest.request('/login', {'login': 'student', 'password': 'GrantDemo2026', 'csrf': guest.csrf('/login')}, status=401)
        owner.login('organizer')
        student.login('student')
        other_student.login('student2')
        other_owner.login('organizer2')
        check('T01 Вход и разделение кабинетов')

        contest_data = {'title': 'Зелёный кампус — тест', 'description': 'Конкурс инициатив по экологии кампуса.',
                        'deadline': str(today() + timedelta(days=14)), 'budget': 80000}
        contest, page = owner.request('/contests/new', contest_data | {'csrf': owner.csrf()})
        assert 'Конкурс опубликован.' in page and 'Зелёный кампус — тест' in student.request('/')[1]
        check('T02 Публикация появляется в каталоге')

        apply = contest + '/apply'
        entry_data = {'csrf': student.csrf(contest), 'title': 'Станция раздельного сбора',
                      'summary': 'Установим контейнеры и проведём месячный замер.', 'amount': 24000}
        entry, page = student.request(apply, entry_data)
        assert 'Заявка отправлена.' in page and '<span class="pill submitted">В обработке</span>' in page
        assert '<span class="pill review">На проверке</span>' not in page
        assert 'Станция раздельного сбора' in owner.request('/queue')[1]
        check('T03 Подача заявки видна обеим сторонам')

        student.request(apply, entry_data, status=409)
        other_student.request(apply, entry_data | {'csrf': other_student.csrf(), 'amount': 80001}, status=422)
        other_student.request(apply, entry_data | {'csrf': other_student.csrf(), 'summary': ''}, status=422)
        check('T04 Дубликат, превышение лимита и пустое описание отклонены')

        decision = entry + '/decision'
        student.request('/contests/new', status=403)
        student.request('/contests/new', contest_data | {'csrf': student.csrf()}, status=403)
        student.request(decision, {'csrf': student.csrf(), 'status': 'review'}, status=403)
        owner.request(apply, entry_data | {'csrf': owner.csrf()}, status=403)
        check('T05 Сервер запрещает действия неподходящей роли')

        other_student.request(entry, status=404)
        other_owner.request(entry, status=404)
        other_owner.request(decision, {'csrf': other_owner.csrf(), 'status': 'review'}, status=404)
        check('T06 Чужая заявка недоступна')

        owner.request(decision, {'status': 'review'}, status=403)
        owner.request(decision, {'csrf': owner.csrf(), 'status': 'approved', 'comment': 'Согласовано.'}, status=409)
        _, page = owner.request(decision, {'csrf': owner.csrf(), 'status': 'review'})
        assert '<span class="pill review">На проверке</span>' in page
        owner.request(decision, {'csrf': owner.csrf(), 'status': 'approved'}, status=422)
        check('T07 Токен формы, порядок статусов и комментарий обязательны')

        comment = 'Одобрено для пилота в одном корпусе.'
        owner.request(decision, {'csrf': owner.csrf(), 'status': 'approved', 'comment': comment})
        _, page = student.request(entry)
        assert all(text in page for text in ('Одобрено / В работе', 'На проверке', comment))
        owner.request(decision, {'csrf': owner.csrf(), 'status': 'rejected', 'comment': 'Повторное решение.'}, status=409)
        check('T08 Итог и история видны студенту, повторное решение отклонено')

        entry2, _ = other_student.request(apply, entry_data | {'csrf': other_student.csrf(), 'title': 'Альтернативный проект'})
        owner.request(entry2 + '/decision', {'csrf': owner.csrf(), 'status': 'review'})
        owner.request(entry2 + '/decision', {'csrf': owner.csrf(), 'status': 'rejected', 'comment': 'Нужна новая смета.'})
        assert 'Отклонено' in other_student.request(entry2)[1]
        check('T09 Ветка отклонения работает')

        verify_reviews(base, owner, student, other_student, other_owner)
        verify_reports(base, entry, owner, student, other_student, other_owner)
        verify_contest_formats(owner, student, other_student, other_owner)
        verify_grant_modules(owner, student, other_student, other_owner)

        student.request('/logout', {'csrf': student.csrf()})
        student.request(entry, status=401)
        check('T10 Выход прекращает доступ')
    finally:
        stop(process)

    process, base = run_server(db)
    try:
        restored = Browser(base)
        restored.login('student')
        page = restored.request(entry)[1]
        assert all(text in page for text in ('Станция раздельного сбора', '24 000 ₽', 'Одобрено / В работе', comment))
        check('T11 Заявка, сумма и решение сохранились после перезапуска')
    finally:
        stop(process)


def verify_reviews(base, owner, student, other_student, other_owner):
    expert, second = Browser(base), Browser(base)
    expert.login('expert')
    second.login('expert2')
    contest, _ = owner.request('/contests/new', {
        'csrf': owner.csrf(), 'title': 'Экспертный конкурс', 'description': 'Конкурс проектов с экспертной комиссией.',
        'deadline': str(today() + timedelta(days=14)), 'budget': 40000, 'total_budget': 50000,
    })
    ranking = contest + '/ranking'
    other_owner.request(ranking, status=404)
    student.request(ranking, status=403)
    entries = []
    for applicant, name in [(student, '=Проект первый'), (other_student, 'Проект второй')]:
        entry, _ = applicant.request(contest + '/apply', {
            'csrf': applicant.csrf(), 'title': name, 'summary': 'Социальная польза для студентов кампуса.',
            'amount': 30000,
        })
        entries.append(entry)
        review = entry.replace('/applications/', '/reviews/')
        expert.request(review, status=404)
        owner.request(entry + '/decision', {'csrf': owner.csrf(), 'status': 'review'})
        form = owner.request(entry)[1]
        ids = re.findall(r'<option value="(\d+)">Эксперт №', form)
        assert len(ids) == 2
        for expert_id in ids:
            owner.request(entry + '/assign', {'csrf': owner.csrf(), 'expert_id': expert_id})
        owner.request(entry + '/assign', {'csrf': owner.csrf(), 'expert_id': ids[0]}, status=409)
        owner.request(entry + '/decision', {
            'csrf': owner.csrf(), 'status': 'approved', 'comment': 'Утверждено координатором.',
        }, status=409)
        for person, grade in [(expert, 5), (second, 4)]:
            form = {'csrf': person.csrf(), 'impact': grade if applicant is student else 3,
                    'feasibility': grade, 'budget_score': grade}
            person.request(review, form | {'impact': 6}, status=422)
            person.request(review, form)
            person.request(review, form, status=409)
        applicant.request(review, status=403)
    check('T12 Назначения, доступ эксперта, границы баллов и запрет повтора')

    _, html = owner.request(ranking)
    assert '90.0' in html and '78.0' in html and html.index('Проект первый') < html.index('Проект второй')
    check('T13 Рейтинг по средневзвешенному баллу')

    decision = {'csrf': owner.csrf(), 'status': 'approved', 'comment': 'Утверждено координатором.'}
    owner.request(entries[0] + '/decision', decision)
    owner.request(entries[1] + '/decision', decision, status=409)
    assert 'Одобрено / В работе' in student.request(entries[0])[1]
    _, export = owner.request(ranking + '/csv')
    assert "'=Проект первый" in export and '90,0' in export and '20000' in export
    check('T14 Бюджет, итог для студента и экспорт CSV')


PHOTO_FIXTURE = b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAIA'
    'AAUAAen63NgAAAAASUVORK5CYII='
)
REPORT_RESULT = 'Полка установлена, правила обмена размещены на стенде.'


def submit_project_report(browser, path, *, photo=PHOTO_FIXTURE, status=200, **extra):
    boundary = 'grantdesk-test-multipart'
    fields = {'csrf': browser.csrf(path), 'result': REPORT_RESULT} | extra
    chunks = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
              for name, value in fields.items()]
    chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="pixel.png"\r\n'
                  'Content-Type: image/png\r\n\r\n'.encode() + photo + b'\r\n')
    chunks.append(f'--{boundary}--\r\n'.encode())
    return browser.request(path, b''.join(chunks), status=status,
                           content_type=f'multipart/form-data; boundary={boundary}')


def verify_reports(base, approved, owner, student, other_student, other_owner):
    report = approved + '/report'
    expert = Browser(base)
    expert.login('expert')
    other_student.request(report, status=404)
    expert.request(report, status=404)
    assert 'Фактические расходы' not in student.request(report)[1]
    submit_project_report(student, report, photo=b'not an image', status=422)
    submit_project_report(student, report, csrf='invalid', status=403)
    _, page = submit_project_report(student, report, expenses='300')
    assert REPORT_RESULT in page and 'На проверке' in page and '300 ₽' not in page
    image_path = re.search(r'<img class="report-photo" src="([^"]+)', page)[1]
    assert student.request(image_path, binary=True)[1] == PHOTO_FIXTURE
    _, application = student.request(approved)
    assert 'На проверке' in application and image_path in application and 'Отчёт отправлен на проверку' in application
    assert owner.request(image_path, binary=True)[1] == PHOTO_FIXTURE
    other_student.request(image_path, status=404)
    other_owner.request(image_path, status=404)
    expert.request(image_path, status=404)
    submit_project_report(student, report, status=409)
    check('T15 Фото, проверка формата, защита формы и полномочий')

    decision = {'csrf': owner.csrf(report), 'report_id': image_path.split('/')[-1]}
    owner.request(report + '/decision', decision | {'state': 'returned'}, status=422)
    owner.request(report + '/decision', decision | {'state': 'returned', 'feedback': 'Добавьте описание результата.'})
    assert 'Добавьте описание результата.' in student.request(report)[1]
    _, page = submit_project_report(student, report, result='Установлена полка и проведена встреча студентов.')
    new_image = re.search(r'<img class="report-photo" src="([^"]+)', page)[1]
    assert new_image != image_path and 'Предыдущие версии' in page
    latest_sent = re.search(r'<p>Отправлен ([^<]+) \(МСК\)</p>', page)[1]
    _, queue = owner.request('/reports')
    assert '<th>Отправлен (МСК)</th>' in queue
    report_row = re.search(r'<tr>(?:(?!</tr>).)*href="' + report + r'"(?:(?!</tr>).)*</tr>', queue)[0]
    assert f'<td>{latest_sent}</td>' in report_row
    owner.request(report + '/decision', decision | {'state': 'accepted'}, status=409)
    owner.request(report + '/decision', decision | {'state': 'accepted', 'report_id': new_image.split('/')[-1]})
    assert 'Принят' in student.request(report)[1]
    _, application = student.request(approved)
    assert application.count('Отчёт отправлен на проверку') == 2
    assert 'Отчёт возвращён на доработку' in application and 'Отчёт принят' in application
    check('T16 Возврат, новая версия, запрет устаревшего решения и принятие')

    contest, _ = owner.request('/contests/new', {'csrf': owner.csrf(), 'title': 'Конкурс с отчётом по расходам',
        'description': 'Конкурс для проверки обязательных расходов.', 'deadline': str(today() + timedelta(days=14)),
        'budget': 80000, 'expenses_required': '1'})
    entry, _ = student.request(contest + '/apply', {'csrf': student.csrf(), 'title': 'Открытая мастерская',
        'summary': 'Учебный проект открытой мастерской.', 'amount': 10000})
    owner.request(entry + '/decision', {'csrf': owner.csrf(), 'status': 'review'})
    owner.request(entry + '/decision', {'csrf': owner.csrf(), 'status': 'approved', 'comment': 'Проект одобрен.'})
    path = entry + '/report'
    assert 'Фактические расходы' in student.request(path)[1]
    submit_project_report(student, path, status=422)
    _, page = submit_project_report(student, path, expenses='0')
    assert 'Расходы по отчёту: 0 ₽' in page
    check('T17 Расходы обязательны по настройке конкурса и допускают ноль')


def verify_contest_formats(owner, student, second, other_owner):
    title = 'Простой конкурс'
    settings = {'csrf': owner.csrf(), 'title': title, 'description': 'Конкурс без экспертного оценивания.',
                'deadline': str(today() + timedelta(days=14)), 'budget': 30000, 'total_budget': 40000,
                'evaluation': 'direct', 'expenses_required': '1'}
    owner.request('/contests/new', settings | {'evaluation': 'unknown'}, status=422)
    contest, _ = owner.request('/contests/new', settings)
    entries = []
    for applicant, name in [(student, 'Первая инициатива'), (second, 'Вторая инициатива')]:
        entry, _ = applicant.request(contest + '/apply', {
            'csrf': applicant.csrf(), 'title': name, 'summary': 'Учебный проект для студенческого сообщества.',
            'amount': 25000,
        })
        page = owner.request(entry + '/decision', {'csrf': owner.csrf(), 'status': 'review'})[1]
        assert 'Назначить эксперта' not in page
        owner.request(entry + '/assign', {'csrf': owner.csrf(), 'expert_id': 5}, status=409)
        entries.append(entry)
    decision = {'csrf': owner.csrf(), 'status': 'approved', 'comment': 'Утверждено координатором.'}
    owner.request(entries[0] + '/decision', decision)
    owner.request(entries[1] + '/decision', decision, status=409)
    _, registry = owner.request(contest + '/ranking')
    assert 'Реестр и бюджет' in registry and '15 000 ₽' in registry and '<th>Балл</th>' not in registry
    assert 'Балл из 100' not in owner.request(contest + '/ranking/csv')[1]
    check('T18 Прямое решение без экспертов, бюджет и выгрузка реестра')

    student.request('/contests/summary', status=403)
    assert title not in other_owner.request('/contests/summary')[1]
    assert title in owner.request('/contests/summary')[1]
    other_owner.request(contest + '/reuse', status=404)
    _, form = owner.request(contest + '/reuse')
    assert f'value="{title}"' in form and 'value="direct" selected' in form and 'value="40000"' in form
    assert 'name="expenses_required" value="1" checked' in form
    repeat, page = owner.request('/contests/new', settings | {'title': 'Следующий простой конкурс'})
    assert repeat != contest and 'Заявок пока нет.' in page
    assert 'Первая инициатива' not in owner.request(repeat + '/ranking')[1]
    check('T19 Сводка и повторный запуск с копированием только настроек')


def verify_grant_modules(owner, student, second, other_owner):
    title = 'Социальные инициативы'
    programs = json.dumps([{'title': 'Польза для студентов','max_points':'10'},
                           {'title':'Реалистичность плана','max_points':'8'}], ensure_ascii=False)
    params = {'csrf': owner.csrf(), 'title': title, 'description': 'Конкурс для проверки полного цикла.',
              'deadline': str(today() + timedelta(days=14)), 'budget': 12000, 'total_budget': 16000,
              'evaluation': 'direct', 'track': 'social', 'finance_mode': 'detailed',
              'labor_limit': '100', 'criteria': programs}
    contest, _ = owner.request('/contests/new', params)
    other_owner.request(contest + '/edit', status=404)
    owner.request(contest + '/edit', params)
    _, form = student.request(contest)
    assert 'Критерии оценивания' in form and 'data-labor-limit="0"' in form
    assert 'value="labor"' not in form
    item = {'category':'supplies','title':'Материалы','quantity':'1','unit_price':'6500',
            'justification':'Нужны для студентского проекта.','source_url':'https://example.org/price'}
    extra = item | {'category':'equipment','title':'Контейнеры','unit_price':'3500'}
    wrong = json.dumps([item | {'category':'labor'},extra])
    data = {'csrf':student.csrf(contest),'title':'Обмен ресурсами','summary':'Проведём открытый обмен учебными ресурсами.'}
    student.request(contest + '/apply', data | {'intent':'draft','title':'Черновая версия'})
    assert 'Черновая версия' in student.request(contest)[1]
    assert 'Черновик' in student.request('/my')[1]
    student.request(contest + '/apply', data | {'budget_rows':wrong}, status=422)
    valid = json.dumps([item,extra],ensure_ascii=False)
    first, _ = student.request(contest + '/apply', data | {'budget_rows':valid})
    assert 'Черновик' not in student.request('/my')[1]
    second_entry, _ = second.request(contest + '/apply', data | {'csrf':second.csrf(contest),
                                                                'title':'Обмен оборудованием','budget_rows':valid})
    owner.request(contest + '/edit', params, status=409)
    check('T20 Направление, запрет оплаты труда, критерии, черновик и защита настроек')

    for entry, scores in ((first,(9,8)),(second_entry,(8,6))):
        _, page = owner.request(entry + '/decision', {'csrf':owner.csrf(),'status':'review'})
        keys = re.findall(r'name="(score_\d+)"',page)
        assert len(keys)==2
        owner.request(entry + '/scores', {'csrf':owner.csrf(),keys[0]:'11',keys[1]:'0'}, status=422)
        owner.request(entry + '/scores', {'csrf':owner.csrf()} | dict(zip(keys,scores)))
    dist=contest + '/distribution'
    _, page=owner.request(dist)
    assert '17 / 18' in page and 'Рекомендован к победе' in page and 'Недостаточно бюджета' in page
    assert page.index('Обмен ресурсами') < page.index('Обмен оборудованием')
    token = re.search(r'name="winners" value="([^"]+)',page)[1]
    owner.request(dist, {'csrf':owner.csrf(),'winners':'incorrect'},status=409)
    owner.request(dist, {'csrf':owner.csrf(),'winners':token})
    assert 'Одобрено / В работе' in student.request(first)[1]
    assert 'На проверке' in second.request(second_entry)[1]
    check('T21 Оценочный лист, рекомендация в пределах фонда и утверждение победителей')

    cash=first + '/finance'
    _, page=student.request(cash)
    items=re.findall(r'name="item_(\d+)"',page)
    version=re.search(r'name="version" value="(\d+)"',page)[1]
    over={'csrf':student.csrf(), 'item':items[0], 'amount':'7500'}
    number=submit_document(student,cash+'/spending',over,status=409)[1]
    assert '1 000 ₽' in number and '#budget-change' in number
    change = {'csrf':student.csrf(),'version':version,'reason':'Подорожали материалы у поставщика.',
              f'item_{items[0]}':'7500',f'item_{items[1]}':'2500',f'source_{items[0]}':'https://example.org/new-product'}
    student.request(cash+'/change',change|{f'item_{items[1]}':'3500'},status=422)
    owner.request('/contests/new', params | {'title':'Новый конкурс без заявок'})
    _, newest = owner.request('/queue')
    assert newest.index('Новый конкурс без заявок') < newest.index(title)
    assert 'Последнее изменение (МСК)' in newest
    assert moscow_time('2026-12-27 22:10:05') == '28.12.2026 01:10:05'
    student.request(cash+'/change',change)
    _, page=owner.request(cash)
    request_id=re.search(r'name="request_id"[^>]*value="(\d+)"',page)[1]
    assert 'Было' in page and 'Стало' in page and 'href="https://example.org/new-product"' in page
    assert 'Согласование сметы' in owner.request(first)[1]
    _, updated = owner.request('/queue')
    assert 'Открыть запрос' in updated
    assert updated.index(title) < updated.index('Новый конкурс без заявок')
    owner.request(cash+'/change/decision',{'csrf':owner.csrf(),'state':'accepted','request_id':request_id})
    _, page=student.request(cash)
    new_item=re.search(r'name="item" value="(\d+)"',page)[1]
    assert new_item != items[0] and '7 500 ₽' in page and 'href="https://example.org/new-product"' in page
    assert 'Согласование сметы' not in owner.request(first)[1]
    assert 'Одобрено / В работе' in owner.request(first)[1]
    _, page=submit_document(student,cash+'/spending',over|{'item':new_item})
    receipt=re.search(r'(/applications/\d+/finance/receipt/\d+)"',page)[1]
    assert 'На проверке' in page
    other_owner.request(receipt,status=404)
    owner.request(receipt+'/check',{'csrf':owner.csrf(),'state':'accepted'})
    assert '7 500 ₽' in student.request(cash)[1]
    other_item = re.findall(r'name="item" value="(\d+)"', page)[1]
    details = over | {'item': other_item, 'amount': '500', 'document_link': 'https://example.org/receipt'}
    submit_document(student, cash+'/spending', details, status=422)
    _, linked = submit_document(student, cash+'/spending', details, with_file=False)
    assert 'href="https://example.org/receipt"' in linked
    latest_receipt = int(receipt.rsplit('/',1)[1]) + 1
    owner.request(cash+f'/receipt/{latest_receipt}/check', {'csrf':owner.csrf(),'state':'accepted'})
    assert 'Утверждённая смета' in student.request(cash+'/print')[1]
    try:
        import reportlab
    except ImportError:
        student.request(cash+'/pdf', status=503)
    else:
        assert student.request(cash+'/pdf',binary=True)[1].startswith(b'%PDF-')
    check('T22 Переплата, статус согласования, новая ссылка на товар, документы и План / Факт')

    cert=first+'/certificate'
    student.request(cert,status=404)
    _, page=submit_project_report(student,first+'/report')
    assert REPORT_RESULT in page
    _, review=owner.request(first+'/report')
    report_id=re.search(r'name="report_id" value="(\d+)"',review)[1]
    owner.request(first+'/report/decision',{'csrf':owner.csrf(),'report_id':report_id,'state':'accepted'})
    assert 'Завершено' in student.request(first)[1]
    _, page=student.request(cert)
    assert all(value in page for value in ('Студент ФИО','Социальный / Внутривузовский','GD-','10 000 ₽','data-print'))
    assert 'UTC' not in page
    second.request(cert,status=404)
    check('T23 Завершение заявки и сертификат только для владельца')

    plain, _=owner.request('/contests/new',params|{'track':'travel','finance_mode':'none',
                                                   'title':'Конкурс идей','budget':'','total_budget':''})
    _, plain_page=student.request(plain)
    assert 'name="amount"' not in plain_page and 'data-budget-editor' not in plain_page
    plain_entry, _=student.request(plain+'/apply',data|{'title':'Идея без финансирования'})
    assert 'Смета и расходы' not in student.request(plain_entry)[1]
    simple, _=owner.request('/contests/new',params|{'track':'startup','finance_mode':'simple',
                                                    'title':'Упрощённый конкурс'})
    student.request(simple+'/apply',data|{'amount':8000},status=422)
    simple_entry, _=student.request(simple+'/apply',data|{'amount':8000,'justification':'Оплата материалов для прототипа.'})
    assert 'Расходы по проекту' in student.request(simple_entry+'/finance')[1]
    check('T24 Режимы без сметы и упрощённого учёта')


def submit_document(browser, path, values, status=200, *, with_file=True):
    boundary='grantdesk-test-document'
    chunks=[f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k,v in values.items()]
    header=f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="pixel.png"\r\nContent-Type: image/png\r\n\r\n'
    if with_file:
        chunks.extend([header.encode(), PHOTO_FIXTURE, b'\r\n'])
    chunks.append(f'--{boundary}--\r\n'.encode())
    return browser.request(path,b''.join(chunks),status=status,content_type=f'multipart/form-data; boundary={boundary}')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='grantdesk-test-') as tmp:
        verify(Path(tmp) / 'acceptance.sqlite3')
    print('Итого: 24 из 24 проверок.')
