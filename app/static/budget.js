'use strict';

for (const editor of document.querySelectorAll('[data-budget-editor]')) {
  const rows = editor.querySelector('[data-budget-rows]');
  const template = editor.querySelector('template');
  const field = editor.querySelector('[name="budget_rows"]');
  const form = editor.closest('form');
  const submit = form.querySelector('button[type="submit"]');
  const add = editor.querySelector('[data-add-budget]');
  const progress = editor.querySelector('progress');
  const msg = editor.querySelector('[data-budget-message]');
  const laborLimit = Number(editor.dataset.laborLimit);
  const ceiling = Number(editor.dataset.ceiling);
  const formatMoney = new Intl.NumberFormat('ru-RU');
  const maxRows = 10;

  function recalculate() {
    const current = [...rows.querySelectorAll('[data-budget-row]')];
    const records = current.map(row => {
      const record = {};
      for (const input of row.querySelectorAll('[data-budget-value]')) {
        record[input.dataset.budgetValue] = input.value;
      }
      const amount = (Number(record.quantity) || 0) * (Number(record.unit_price) || 0);
      row.querySelector('[data-budget-subtotal]').textContent = formatMoney.format(amount) + ' ₽';
      row.querySelector('[data-remove-budget]').disabled = current.length < 2;
      return {...record, amount};
    });
    const total = records.reduce((sum, record) => sum + record.amount, 0);
    const labor = records.filter(record => record.category === 'labor')
      .reduce((sum, record) => sum + record.amount, 0);
    const ratio = total ? labor / total * 100 : 0;
    progress.value = ratio;
    editor.querySelector('[data-budget-total]').textContent = formatMoney.format(total) + ' ₽';
    editor.querySelector('[data-labor-value]').textContent = ratio.toLocaleString('ru-RU', {maximumFractionDigits: 2}) + '%';
    const error = labor * 100 > total * laborLimit ? 'Превышен лимит оплаты труда.'
      : total > ceiling ? 'Превышен лимит заявки.'
      : total < 1 ? 'Добавьте расходы.' : '';
    msg.textContent = error;
    submit.disabled = Boolean(error);
    add.disabled = current.length >= maxRows;
    field.value = JSON.stringify(records.map(({amount, ...record}) => record));
  }

  rows.addEventListener('input', recalculate);
  rows.addEventListener('change', recalculate);
  rows.addEventListener('click', event => {
    const button = event.target.closest('[data-remove-budget]');
    if (button && rows.children.length > 1) {
      button.closest('[data-budget-row]').remove();
      recalculate();
    }
  });
  add.addEventListener('click', () => {
    if (rows.children.length >= maxRows) return;
    const row = template.content.cloneNode(true);
    const title = row.querySelector('[data-budget-value="title"]');
    rows.append(row);
    recalculate();
    title.focus();
  });
  recalculate();
}
for (const button of document.querySelectorAll('[data-print]')) {
  button.addEventListener('click', () => window.print());
}
for (const form of document.querySelectorAll('[data-finance-policy]')) {
  const track = form.querySelector('[name="track"]');
  const mode = form.querySelector('[name="finance_mode"]');
  const limit = form.querySelector('[name="labor_limit"]');
  const hint = form.querySelector('[data-labor-hint]');
  const expenses = form.querySelector('[data-legacy-expenses]');
  if (!track || !mode) continue;
  let nonSocialLimit = limit.value;
  let socialWasSelected = track.value === 'social';
  function financeControls() {
    const social = track.value === 'social';
    if (social && !socialWasSelected) nonSocialLimit = limit.value;
    if (!social && socialWasSelected) limit.value = nonSocialLimit === '0' ? '30' : nonSocialLimit;
    if (social) limit.value = '0';
    socialWasSelected = social;
    limit.disabled = social || mode.value !== 'detailed';
    limit.closest('[data-labor-policy]').hidden = mode.value === 'none' || (mode.value !== 'detailed' && !social);
    hint.hidden = !social;
    expenses.hidden = mode.value === 'none';
    expenses.querySelector('input').disabled = expenses.hidden;
    for (const section of form.querySelectorAll('[data-amount-policy]')) {
      section.hidden = mode.value === 'none';
      section.querySelector('input').disabled = section.hidden;
    }
  }
  track.addEventListener('change', financeControls);
  mode.addEventListener('change', financeControls);
  financeControls();

  const editor = form.querySelector('[data-criteria-editor]');
  const container = editor.querySelector('[data-criteria-rows]');
  const field = editor.querySelector('[name="criteria"]');
  const template = editor.querySelector('template');
  const presets = JSON.parse(editor.dataset.templates);
  function sync() {
    const rows = [...container.children].map(row => ({
      title: row.querySelector('[data-criterion-title]').value,
      max_points: row.querySelector('[data-criterion-max]').value
    }));
    field.value = JSON.stringify(rows);
    editor.querySelector('[data-add-criterion]').disabled = rows.length >= 10;
  }
  function add(row = {title: '', max_points: 10}) {
    if (container.children.length >= 10) return;
    const clone = template.content.cloneNode(true);
    clone.querySelector('[data-criterion-title]').value = row.title;
    clone.querySelector('[data-criterion-max]').value = row.max_points;
    container.append(clone);
    sync();
  }
  function preset() {
    container.replaceChildren();
    for (const title of presets[track.value]) add({title, max_points: 10});
  }
  const saved = JSON.parse(field.value);
  if (saved.length) saved.forEach(add);
  else preset();
  editor.querySelector('[data-fill-criteria]').addEventListener('click', preset);
  editor.querySelector('[data-add-criterion]').addEventListener('click', () => add());
  container.addEventListener('input', sync);
  container.addEventListener('click', event => {
    if (event.target.closest('[data-remove-criterion]')) {
      event.target.closest('.criterion-row').remove();
      sync();
    }
  });
  form.addEventListener('submit', event => {
    if (!container.children.length) {
      event.preventDefault();
      add();
      container.querySelector('[data-criterion-title]').reportValidity();
      container.querySelector('[data-criterion-title]').focus();
    }
  });
}

for (const sheet of document.querySelectorAll('[data-score-sheet]')) {
  function recalculateScore() {
    const points = [...sheet.querySelectorAll('input[type="number"]')]
      .reduce((sum, field) => sum + (Number(field.value) || 0), 0);
    sheet.querySelector('output').textContent = points;
  }
  sheet.addEventListener('input', recalculateScore);
  recalculateScore();
}
