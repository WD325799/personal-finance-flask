/* =========================================================
   个人财务记账系统 · 前端脚本
   数据全部通过 Servlet 接口读写数据库
   ========================================================= */

const $  = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const money = (n) => '¥' + (Number(n) || 0).toLocaleString('zh-CN',
    {minimumFractionDigits: 2, maximumFractionDigits: 2});
const pad2 = (n) => String(n).padStart(2, '0');
const monthLabel = (m) => {
    if (!m || !/^\d{4}-\d{2}$/.test(m)) return m || '—';
    const p = m.split('-');
    return p[0] + '年' + Number(p[1]) + '月';
};
const PALETTE = ['#5aa9ff','#ff9ec4','#8ec9ff','#ffc2d8','#7c6bff','#5fd6b0','#ffc46b','#c3b1ff','#8fd0a8','#b9c9de'];
const THRESHOLD = 0.8;
/* 主题色：图表跟随深色模式 */
function cssVar(name, def) {
    const v = getComputedStyle(document.body).getPropertyValue(name);
    return (v && v.trim()) || def;
}
const C_GRID = () => cssVar('--grid', '#eef1f7');
const C_AXIS = () => cssVar('--axis', '#7a8394');
const C_TEXT = () => cssVar('--text', '#1e2430');

let META = {today: '', month: '', cats: {expense: [], income: []}, months: [], db: ''};
let FORM_TYPE = 'expense';
let VIEW = 'dash';
let EDIT_ID = null;
let ME = null;
let USERS = [];

const ROLE_TEXT = {admin: '管理员', user: '普通用户'};
const isAdmin = () => !!(ME && ME.role === 'admin');

function toast(msg) {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(t._tid);
    t._tid = setTimeout(() => t.classList.remove('show'), 2200);
}

/* ---------------- 接口封装 ---------------- */
async function api(path, opt) {
    const init = Object.assign({headers: {'Content-Type': 'application/json'}}, opt || {});
    if (init.body instanceof FormData) {
        delete init.headers['Content-Type'];   // 让浏览器自己带 boundary
    } else if (init.body && typeof init.body !== 'string') {
        init.body = JSON.stringify(init.body);
    }
    const resp = await fetch('api/' + path, init);
    if (resp.status === 401) {
        location.href = 'login';
        throw new Error('登录已失效，请重新登录');
    }
    if (!resp.ok) {
        let msg = '请求失败（' + resp.status + '）';
        try { const j = await resp.json(); msg = j.msg || msg; } catch (e) {}
        throw new Error(msg);
    }
    const ct = resp.headers.get('content-type') || '';
    return ct.indexOf('json') >= 0 ? resp.json() : resp.text();
}

/* ---------------- 启动 ---------------- */
async function boot() {
    initTheme();
    const d = new Date();
    const w = ['日','一','二','三','四','五','六'][d.getDay()];
    $('#todayLabel').textContent = `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日 周${w}`;

    $$('#nav button').forEach(b => b.addEventListener('click', () => setView(b.dataset.v)));

    // 先确认登录状态：没登录直接去登录页
    try {
        const me = await api('auth/me');
        ME = me.user || null;
    } catch (e) {
        return;
    }
    if (!ME) { location.href = 'login'; return; }
    paintWho();
    bindUserEvents();

    try {
        META = await api('meta');
    } catch (e) {
        toast('后端没启动？' + e.message);
        return;
    }
    if (!META.today) {
        META.today = d.toISOString().slice(0, 10);
    }
    META.month = META.month || META.today.slice(0, 7);

    $('#fDate').value = META.today;
    refreshCatSelect();
    updateStreak();
    initSimCat();
    renderTemplates();
    const qv = (new URLSearchParams(location.search).get('v') || '');
    setView(VIEWS.indexOf(qv) >= 0 ? qv : 'dash');
    window.addEventListener('resize', debounce(() => setView(VIEW), 200));
}

function debounce(fn, ms) {
    let t;
    return function () { clearTimeout(t); t = setTimeout(fn, ms); };
}

const VIEWS = ['dash','record','stats','budget','force','report','ai','user'];
function setView(v) {
    if (VIEWS.indexOf(v) < 0) v = 'dash';
    VIEW = v;
    $$('#nav button').forEach(b => b.classList.toggle('on', b.dataset.v === v));
    $$('.view').forEach(s => s.classList.remove('on'));
    $('#v-' + v).classList.add('on');
    const fns = {dash: renderDash, record: renderRecord, stats: renderStats,
                 budget: renderBudget, force: renderForce, report: renderReport, ai: renderAI,
                 user: renderUser};
    try { fns[v](); } catch (e) { toast(e.message); }
}

/* ---------------- 月份下拉 ---------------- */
function fillMonths(sel, withAll) {
    const months = META.months && META.months.length ? META.months.slice() : [META.month];
    let html = months.map(m => `<option value="${m}">${monthLabel(m)}</option>`).join('');
    if (withAll) html += '<option value="all">全部月份</option>';
    const keep = sel.value;
    sel.innerHTML = html;
    if (keep && Array.from(sel.options).some(o => o.value === keep)) {
        sel.value = keep;
    } else {
        sel.value = withAll ? 'all' : months[0];
    }
}

function refreshCatSelect(type) {
    type = type || FORM_TYPE;
    $('#fCat').innerHTML = META.cats[type].map(c => `<option>${esc(c)}</option>`).join('');
}

/* =========================================================
   画布图表
   ========================================================= */
function hiDPI(cv) {
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth || 300, h = cv.clientHeight || 240;
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
    const ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return {ctx, w, h};
}

function drawDonut(cv, items, emptyText) {
    const {ctx, w, h} = hiDPI(cv);
    const total = items.reduce((a, i) => a + i.value, 0);
    const cx = w / 2, cy = h / 2, R = Math.min(w, h) / 2 - 6, r = R * 0.58;
    if (total <= 0) {
        ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2);
        ctx.strokeStyle = C_GRID(); ctx.lineWidth = R - r; ctx.stroke();
        ctx.fillStyle = C_AXIS(); ctx.font = '13px "Microsoft YaHei"';
        ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText(emptyText || '暂无数据', cx, cy);
        return;
    }
    let a = -Math.PI / 2;
    items.forEach(it => {
        const ang = it.value / total * Math.PI * 2;
        ctx.beginPath(); ctx.arc(cx, cy, R, a, a + ang);
        ctx.strokeStyle = it.color; ctx.lineWidth = R - r; ctx.stroke();
        a += ang;
    });
    ctx.fillStyle = C_TEXT(); ctx.font = 'bold 17px "Microsoft YaHei"';
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(money(total), cx, cy - 8);
    ctx.fillStyle = C_AXIS(); ctx.font = '12px "Microsoft YaHei"';
    ctx.fillText('合计', cx, cy + 14);
}

function drawBars(cv, labels, aData, bData) {
    const {ctx, w, h} = hiDPI(cv);
    const pl = 8, pr = 8, pt = 16, pb = 26;
    const ih = h - pt - pb;
    const max = Math.max(1, ...aData, ...bData);
    const steps = 4;
    ctx.font = '11px "Microsoft YaHei"'; ctx.textBaseline = 'middle';
    for (let i = 0; i <= steps; i++) {
        const y = pt + ih - (ih / steps * i);
        ctx.strokeStyle = C_GRID();
        ctx.beginPath(); ctx.moveTo(pl, y); ctx.lineTo(w - pr, y); ctx.stroke();
        ctx.fillStyle = C_AXIS(); ctx.textAlign = 'right';
        ctx.fillText(Math.round(max / steps * i), pl + 34, y);
    }
    const gx = pl + 40, gw = w - pr - gx, slot = gw / labels.length;
    const bw = Math.min(20, slot * 0.28);
    labels.forEach((lb, i) => {
        const base = gx + slot * i + slot / 2;
        const ha = ih * (aData[i] / max), hb = ih * (bData[i] / max);
        ctx.fillStyle = '#12b886';
        roundRect(ctx, base - bw - 2, pt + ih - ha, bw, Math.max(ha, 0.5), 4);
        ctx.fillStyle = '#ff6b8a';
        roundRect(ctx, base + 2, pt + ih - hb, bw, Math.max(hb, 0.5), 4);
        ctx.fillStyle = C_AXIS(); ctx.textAlign = 'center';
        ctx.fillText(lb, base, h - pb / 2 - 2);
    });
}

function roundRect(ctx, x, y, w, h, r) {
    r = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y); ctx.lineTo(x + w - r, y); ctx.arcTo(x + w, y, x + w, y + r, r);
    ctx.lineTo(x + w, y + h - r); ctx.arcTo(x + w, y + h, x + w - r, y + h, r);
    ctx.lineTo(x + r, y + h); ctx.arcTo(x, y + h, x, y + h - r, r);
    ctx.lineTo(x, y + r); ctx.arcTo(x, y, x + r, y, r);
    ctx.closePath(); ctx.fill();
}

function drawLine(cv, labels, values) {
    const {ctx, w, h} = hiDPI(cv);
    const pl = 44, pr = 12, pt = 16, pb = 26;
    const iw = w - pl - pr, ih = h - pt - pb;
    const max = Math.max(1, ...values);
    ctx.font = '11px "Microsoft YaHei"';
    for (let i = 0; i <= 4; i++) {
        const y = pt + ih - (ih / 4 * i);
        ctx.strokeStyle = C_GRID();
        ctx.beginPath(); ctx.moveTo(pl, y); ctx.lineTo(w - pr, y); ctx.stroke();
        ctx.fillStyle = C_AXIS(); ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
        ctx.fillText(Math.round(max / 4 * i), pl - 8, y);
    }
    if (!values.length) return;
    const px = i => pl + (labels.length <= 1 ? iw / 2 : iw / (labels.length - 1) * i);
    const py = v => pt + ih - ih * (v / max);
    const grad = ctx.createLinearGradient(0, pt, 0, pt + ih);
    grad.addColorStop(0, 'rgba(255,107,138,.24)');
    grad.addColorStop(1, 'rgba(255,107,138,0)');
    ctx.beginPath(); ctx.moveTo(px(0), py(values[0]));
    values.forEach((v, i) => ctx.lineTo(px(i), py(v)));
    ctx.lineTo(px(values.length - 1), pt + ih); ctx.lineTo(px(0), pt + ih);
    ctx.closePath(); ctx.fillStyle = grad; ctx.fill();
    ctx.beginPath();
    values.forEach((v, i) => { i ? ctx.lineTo(px(i), py(v)) : ctx.moveTo(px(i), py(v)); });
    ctx.strokeStyle = '#ff6b8a'; ctx.lineWidth = 2; ctx.stroke();
    values.forEach((v, i) => {
        if (values.length > 20 && i % 3) return;
        ctx.beginPath(); ctx.arc(px(i), py(v), 2.6, 0, Math.PI * 2);
        ctx.fillStyle = '#ff6b8a'; ctx.fill();
    });
    ctx.fillStyle = C_AXIS(); ctx.textAlign = 'center'; ctx.textBaseline = 'top';
    const step = Math.ceil(labels.length / 10);
    labels.forEach((lb, i) => {
        if (i % step === 0 || i === labels.length - 1) ctx.fillText(lb, px(i), pt + ih + 8);
    });
}

/** 健康分圆环 */
function drawScore(cv, score, level) {
    const {ctx, w, h} = hiDPI(cv);
    const cx = w / 2, cy = h / 2, R = Math.min(w, h) / 2 - 4, thick = 16;
    const color = score >= 85 ? '#12b886' : score >= 70 ? '#3d8ef0' : score >= 55 ? '#f6a623' : '#ff6b8a';
    ctx.beginPath(); ctx.arc(cx, cy, R - thick / 2, 0, Math.PI * 2);
    ctx.strokeStyle = C_GRID(); ctx.lineWidth = thick; ctx.stroke();
    const end = -Math.PI / 2 + Math.PI * 2 * (score / 100);
    ctx.beginPath(); ctx.arc(cx, cy, R - thick / 2, -Math.PI / 2, end);
    ctx.strokeStyle = color; ctx.lineWidth = thick; ctx.lineCap = 'round'; ctx.stroke();
}

/* =========================================================
   概览
   ========================================================= */
async function renderDash() {
    const m = META.month;
    let st, trend, rows, bud;
    try {
        [st, trend, rows, bud] = await Promise.all([
            api('stats?month=' + m),
            api('trend?end=' + m + '&months=6'),
            api('tx?month=' + m),
            api('budget?month=' + m)
        ]);
    } catch (e) { toast(e.message); return; }

    const inc = st.income, exp = st.expense, bal = inc - exp;
    $('#dIncome').textContent = money(inc);
    $('#dIncomeS').textContent = '共 ' + st.incByCat.reduce((a, c) => a + c.count, 0) + ' 笔';
    $('#dExpense').textContent = money(exp);
    $('#dExpenseS').textContent = '共 ' + st.byCat.reduce((a, c) => a + c.count, 0) + ' 笔';
    $('#dBalance').textContent = (bal < 0 ? '-' : '') + money(Math.abs(bal));
    $('#dBalance').className = 'v ' + (bal >= 0 ? 'c-green' : 'c-red');
    $('#dBalanceS').textContent = bal >= 0 ? '有结余，继续保持' : '本月已超支';

    const total = Number(bud.total) || 0;
    if (total > 0) {
        const left = total - exp;
        $('#dLeft').textContent = (left < 0 ? '-' : '') + money(Math.abs(left));
        $('#dLeft').className = 'v ' + (left < 0 ? 'c-red' : (exp / total >= THRESHOLD ? 'c-amber' : 'c-blue'));
        $('#dLeftS').textContent = '预算 ' + money(total) + ' · 已用 ' + (exp / total * 100).toFixed(1) + '%';
    } else {
        $('#dLeft').textContent = '未设置';
        $('#dLeft').className = 'v c-blue';
        $('#dLeftS').textContent = '点「预算设置」开始';
    }

    // 预算提醒
    const alerts = budgetAlerts(bud, st);
    const bn = $('#dashBanner');
    if (alerts.length) {
        const hasOver = alerts.some(a => a.over);
        bn.className = 'banner show ' + (hasOver ? 'over' : 'warn');
        bn.innerHTML = '⚠️ <b>' + monthLabel(m) + '预算提醒</b><br>' + alerts.map(a => '· ' + esc(a.text)).join('<br>');
    } else {
        bn.className = 'banner';
        bn.innerHTML = '';
    }

    drawBars($('#cOverview'), trend.map(t => Number(t.ym.slice(5)) + '月'),
        trend.map(t => t.income), trend.map(t => t.expense));

    const cats = st.byCat;
    drawDonut($('#cMiniPie'), cats.map((c, i) => ({value: c.amount, color: PALETTE[i % PALETTE.length]})));
    $('#miniPieLegend').innerHTML = cats.map((c, i) =>
        `<span><i style="background:${PALETTE[i % PALETTE.length]}"></i>${esc(c.cat)} ${money(c.amount)}</span>`)
        .join('') || '<span>暂无数据</span>';

    const tb = $('#recentTable tbody');
    const recent = rows.rows.slice(0, 6);
    tb.innerHTML = recent.length ? recent.map(t => `
        <tr>
          <td>${t.date}</td>
          <td><span class="tag ${t.type == 1 ? 'inc' : 'exp'}">${t.type == 1 ? '收入' : '支出'}</span></td>
          <td>${esc(t.cat)}</td>
          <td class="muted">${esc(t.note) || '—'}</td>
          <td class="num" style="color:${t.type == 1 ? '#12b886' : '#ff6b8a'}">
            ${t.type == 1 ? '+' : '-'}${money(t.amount)}</td>
        </tr>`).join('') : '<tr><td colspan="5"><div class="empty">还没有记录，去「记一笔」添加第一条</div></td></tr>';
    $('#recentCount').textContent = '共 ' + rows.count + ' 条记录';
}

function budgetAlerts(bud, st) {
    const out = [];
    const total = Number(bud.total) || 0;
    if (total > 0) {
        const p = st.expense / total;
        if (p >= 1) {
            out.push({over: true, text: `总预算已超支 ${money(st.expense - total)}（${money(st.expense)} / ${money(total)}）`});
        } else if (p >= THRESHOLD) {
            out.push({over: false, text: `总预算已用 ${(p * 100).toFixed(0)}%，剩余 ${money(total - st.expense)}`});
        }
    }
    const cats = bud.cats || {};
    const actual = {};
    st.byCat.forEach(c => actual[c.cat] = c.amount);
    Object.keys(cats).forEach(k => {
        const limit = Number(cats[k]) || 0;
        if (limit <= 0) return;
        const used = actual[k] || 0;
        const p = used / limit;
        if (p >= 1) {
            out.push({over: true, text: `「${k}」超出分类预算 ${money(used - limit)}（${money(used)} / ${money(limit)}）`});
        } else if (p >= THRESHOLD) {
            out.push({over: false, text: `「${k}」已用 ${(p * 100).toFixed(0)}%，剩 ${money(limit - used)}`});
        }
    });
    return out;
}

/* =========================================================
   记一笔
   ========================================================= */
$('#segType').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    FORM_TYPE = b.dataset.type;
    $$('#segType button').forEach(x => {
        x.classList.toggle('on', x === b);
        x.classList.toggle('income', x === b && FORM_TYPE === 'income');
    });
    refreshCatSelect();
});

$('#txForm').addEventListener('submit', async e => {
    e.preventDefault();
    const date = $('#fDate').value;
    const amount = parseFloat($('#fAmount').value);
    const cat = $('#fCat').value;
    const note = $('#fNote').value.trim();
    if (!date || !cat || !isFinite(amount) || amount <= 0) {
        toast('请把日期、分类、金额填完整');
        return;
    }
    try {
        await api('tx', {method: 'POST', body: {date, type: FORM_TYPE, cat, amount, note}});
        $('#fAmount').value = '';
        $('#fNote').value = '';
        toast('已保存：' + cat + ' ' + money(amount));
        await reloadMetaMonths();
        updateStreak();
        HEAT_CACHE = {};
        renderList();
    } catch (err) { toast(err.message); }
});

$('#btnAddCat').addEventListener('click', async () => {
    const name = (prompt('新分类名称（添加到「' + (FORM_TYPE === 'expense' ? '支出' : '收入') + '」）') || '').trim();
    if (!name) return;
    try {
        const r = await api('category', {method: 'POST', body: {name, kind: FORM_TYPE}});
        META = await api('meta');
        refreshCatSelect();
        $('#fCat').value = name;
        toast(r.msg || '已新增分类');
    } catch (err) { toast(err.message); }
});

async function reloadMetaMonths() {
    try {
        META = await api('meta');
    } catch (e) {}
}

async function renderRecord() {
    $('#fDate').value = $('#fDate').value || META.today;
    refreshCatSelect();
    const sel = $('#fltMonth');
    fillMonths(sel, true);
    await renderList();
}

async function renderList() {
    const month = $('#fltMonth').value === 'all' ? '' : $('#fltMonth').value;
    const type = $('#fltType').value;
    const cat = $('#fltCat').value;
    const kw = $('#fltKw').value.trim();
    const qs = `tx?month=${month}&type=${type}&cat=${encodeURIComponent(cat)}&kw=${encodeURIComponent(kw)}`;
    let data;
    try { data = await api(qs); } catch (e) { toast(e.message); return; }

    $('#listSum').textContent = `共 ${data.count} 笔 · 收入 ${money(data.income)} · 支出 ${money(data.expense)} · 结余 ${money(data.income - data.expense)}`;
    const tb = $('#txTable tbody');
    tb.innerHTML = data.rows.length ? data.rows.map(t => `
        <tr>
          <td>${t.date}</td>
          <td><span class="tag ${t.type == 1 ? 'inc' : 'exp'}">${t.type == 1 ? '收入' : '支出'}</span></td>
          <td>${esc(t.cat)}</td>
          <td class="muted">${esc(t.note) || '—'}</td>
          <td class="num" style="color:${t.type == 1 ? '#12b886' : '#ff6b8a'}">
            ${t.type == 1 ? '+' : '-'}${money(t.amount)}</td>
          <td>
            <button class="btn ghost sm" data-edit="${t.id}">编辑</button>
            <button class="btn danger sm" data-del="${t.id}">删除</button>
          </td>
        </tr>`).join('') : '<tr><td colspan="6"><div class="empty">没有符合条件的记录</div></td></tr>';
}

let LIST_STATE = [];
$('#txTable').addEventListener('click', async e => {
    const del = e.target.closest('[data-del]');
    const ed = e.target.closest('[data-edit]');
    if (del) {
        if (!confirm('确定删除这条记录？')) return;
        try {
            await api('tx?id=' + del.dataset.del, {method: 'DELETE'});
            toast('已删除');
            HEAT_CACHE = {};
            renderList();
        } catch (err) { toast(err.message); }
    }
    if (ed) openEdit(ed.dataset.edit);
});

['#fltMonth', '#fltType', '#fltCat'].forEach(s => $(s).addEventListener('change', renderList));
$('#fltKw').addEventListener('input', debounce(renderList, 300));
$('#btnClearFlt').addEventListener('click', () => {
    fillMonths($('#fltMonth'), true);
    $('#fltMonth').value = 'all';
    $('#fltType').value = '';
    $('#fltCat').value = '';
    $('#fltKw').value = '';
    renderList();
});

/* 编辑弹窗 */
async function openEdit(id) {
    try {
        const month = $('#fltMonth').value === 'all' ? '' : $('#fltMonth').value;
        const data = await api(`tx?month=${month}&type=&cat=&kw=`);
        const t = data.rows.find(r => String(r.id) === String(id));
        if (!t) { toast('找不到这条记录'); return; }
        EDIT_ID = t.id;
        $('#eDate').value = t.date;
        $('#eType').value = String(t.type);
        fillEditCats(t.type, t.cat);
        $('#eAmount').value = t.amount;
        $('#eNote').value = t.note || '';
        $('#editDialog').showModal();
    } catch (e) { toast(e.message); }
}

function fillEditCats(type, selected) {
    const list = META.cats[type == 1 ? 'income' : 'expense'];
    $('#eCat').innerHTML = list.map(c =>
        `<option${c === selected ? ' selected' : ''}>${esc(c)}</option>`).join('');
}

$('#eType').addEventListener('change', () => fillEditCats($('#eType').value));
$('#btnEditCancel').addEventListener('click', () => $('#editDialog').close());
$('#editForm').addEventListener('submit', async e => {
    e.preventDefault();
    try {
        await api('tx', {method: 'PUT', body: {
            id: EDIT_ID,
            date: $('#eDate').value,
            type: $('#eType').value,
            cat: $('#eCat').value,
            amount: parseFloat($('#eAmount').value),
            note: $('#eNote').value.trim()
        }});
        $('#editDialog').close();
        toast('修改已保存');
        renderList();
    } catch (err) { toast(err.message); }
});

/* =========================================================
   分类统计
   ========================================================= */
async function renderStats() {
    const sel = $('#statsMonth');
    fillMonths(sel, false);
    drawStats(sel.value);
}
$('#statsMonth').addEventListener('change', () => drawStats($('#statsMonth').value));

async function drawStats(month) {
    let st;
    try { st = await api('stats?month=' + month); } catch (e) { toast(e.message); return; }

    $('#sExp').textContent = money(st.expense);
    $('#sInc').textContent = money(st.income);
    $('#sAvg').textContent = money(st.avgDaily);
    $('#sTop').textContent = st.byCat.length ? st.byCat[0].cat + ' ' + money(st.byCat[0].amount) : '—';

    drawDonut($('#cStatsPie'), st.byCat.map((c, i) => ({value: c.amount, color: PALETTE[i % PALETTE.length]})));
    $('#statsPieLegend').innerHTML = st.byCat.map((c, i) =>
        `<span><i style="background:${PALETTE[i % PALETTE.length]}"></i>${esc(c.cat)} ${money(c.amount)}</span>`)
        .join('') || '<span>暂无数据</span>';

    $('#catTable tbody').innerHTML = st.byCat.length ? st.byCat.map(c => `
        <tr><td>${esc(c.cat)}</td><td class="num">${money(c.amount)}</td>
        <td class="num">${c.count}</td><td class="num">${c.share.toFixed(1)}%</td></tr>`).join('')
        : '<tr><td colspan="4"><div class="empty">暂无数据</div></td></tr>';

    drawLine($('#cDaily'), st.daily.map(d => String(d.d)), st.daily.map(d => d.amount));
    $('#dailyHint').textContent = monthLabel(month) + ' · 日均 ' + money(st.avgDaily);

    renderHeat(st, month);
    $('#dayDetail').innerHTML = '<span class="muted">点上方任意一天，查看当天的每一笔</span>';
}

/* =========================================================
   预算
   ========================================================= */
let BUD_MONTH = '';
async function renderBudget() {
    const sel = $('#budMonth');
    fillMonths(sel, false);
    BUD_MONTH = sel.value;
    await drawBudget();
}
$('#budMonth').addEventListener('change', async () => {
    BUD_MONTH = $('#budMonth').value;
    await drawBudget();
});

async function drawBudget() {
    let bud, st;
    try {
        [bud, st] = await Promise.all([api('budget?month=' + BUD_MONTH), api('stats?month=' + BUD_MONTH)]);
    } catch (e) { toast(e.message); return; }

    const total = Number(bud.total) || 0;
    $('#budTotal').value = total || '';
    const exp = st.expense;
    const actual = {};
    st.byCat.forEach(c => actual[c.cat] = c.amount);

    const bar = $('#barTotal'), fill = bar.firstElementChild;
    const p = total > 0 ? Math.min(exp / total, 1) * 100 : 0;
    fill.style.width = p + '%';
    bar.className = 'bar' + (total > 0 ? (exp / total >= 1 ? ' over' : (exp / total >= THRESHOLD ? ' warn' : '')) : '');
    $('#figTotal').textContent = total > 0 ? money(exp) + ' / ' + money(total) : '未设置预算';
    $('#pctTotal').textContent = total > 0 ? (exp / total * 100).toFixed(1) + '%' : '—';
    $('#pctTotal').style.color = total > 0
        ? (exp / total >= 1 ? '#ff6b8a' : (exp / total >= THRESHOLD ? '#f6a623' : C_AXIS())) : C_AXIS();

    const cats = bud.cats || {};
    const rows = META.cats.expense.filter(c => Number(cats[c]) > 0);
    $('#catBudgetRows').innerHTML = rows.length ? rows.map(c => {
        const amt = Number(cats[c]) || 0, e = actual[c] || 0, r = e / amt;
        const cls = r >= 1 ? 'over' : (r >= THRESHOLD ? 'warn' : '');
        return `<div class="brow">
          <div class="name">${esc(c)}</div>
          <div><div class="bar ${cls}"><div style="width:${Math.min(r, 1) * 100}%"></div></div></div>
          <div class="fig">${money(e)} / ${money(amt)}</div>
          <div class="fig" style="color:${r >= 1 ? '#ff6b8a' : (r >= THRESHOLD ? '#f6a623' : C_AXIS())}">${(r * 100).toFixed(0)}%</div>
        </div>`;
    }).join('') : '<div class="empty">还没有分类预算，在下方表格里填一个试试</div>';

    $('#catBudTable tbody').innerHTML = META.cats.expense.map(c => {
        const amt = Number(cats[c]) || 0, e = actual[c] || 0, left = amt - e;
        const barHtml = amt > 0
            ? `<div class="bar ${e / amt >= 1 ? 'over' : (e / amt >= THRESHOLD ? 'warn' : '')}" style="width:110px">
                 <div style="width:${Math.min(e / amt, 1) * 100}%"></div></div>`
            : '<span class="muted">未设上限</span>';
        return `<tr>
          <td>${esc(c)}</td>
          <td><input type="number" min="0" step="1" data-budcat="${esc(c)}" value="${amt || ''}" placeholder="不限"></td>
          <td class="num">${money(e)}</td>
          <td class="num" style="color:${amt > 0 ? (left < 0 ? '#ff6b8a' : '#12b886') : C_AXIS()}">
            ${amt > 0 ? ((left < 0 ? '-' : '') + money(Math.abs(left))) : '—'}</td>
          <td>${barHtml}</td>
        </tr>`;
    }).join('');
}

$('#btnSaveBud').addEventListener('click', async () => {
    const total = parseFloat($('#budTotal').value) || 0;
    const cats = {};
    $$('#catBudTable [data-budcat]').forEach(inp => {
        const v = parseFloat(inp.value) || 0;
        if (v > 0) cats[inp.dataset.budcat] = v;
    });
    try {
        await api('budget', {method: 'POST', body: {month: BUD_MONTH, total, cats}});
        toast(monthLabel(BUD_MONTH) + ' 预算已保存');
        await drawBudget();
    } catch (e) { toast(e.message); }
});

/* =========================================================
   报表
   ========================================================= */
async function renderReport() {
    const months = META.months && META.months.length ? META.months.slice() : [META.month];
    const oldest = months[months.length - 1];
    if (!$('#rpStart').value) $('#rpStart').value = oldest;
    if (!$('#rpEnd').value) $('#rpEnd').value = months[0];
    await drawReportPreview();
}
['#rpStart', '#rpEnd'].forEach(s => $(s).addEventListener('change', drawReportPreview));

async function drawReportPreview() {
    const start = $('#rpStart').value || META.month;
    const end = $('#rpEnd').value || start;
    let data;
    try {
        data = await api(`report?format=json&start=${start}&end=${end}`);
    } catch (e) { toast(e.message); return; }

    const rows = data.rows || [];
    let inc = 0, exp = 0;
    const agg = {};
    rows.forEach(t => {
        if (t.type == 1) inc += t.amount; else exp += t.amount;
        const key = t.type + '|' + t.cat;
        agg[key] = agg[key] || {cat: t.cat, type: t.type, amount: 0, count: 0};
        agg[key].amount += t.amount;
        agg[key].count++;
    });

    $('#rpInc').textContent = money(inc);
    $('#rpExp').textContent = money(exp);
    $('#rpBal').textContent = (inc - exp < 0 ? '-' : '') + money(Math.abs(inc - exp));
    $('#rpCnt').textContent = rows.length;
    $('#rpRange').textContent = monthLabel(start) + ' 至 ' + monthLabel(end);

    const list = Object.values(agg).sort((a, b) => b.amount - a.amount);
    $('#rpTable tbody').innerHTML = list.length ? list.map(c => `
        <tr><td>${esc(c.cat)}</td>
        <td><span class="tag ${c.type == 1 ? 'inc' : 'exp'}">${c.type == 1 ? '收入' : '支出'}</span></td>
        <td class="num">${money(c.amount)}</td><td class="num">${c.count}</td>
        <td class="num">${(c.amount / (c.type == 1 ? inc : exp) * 100).toFixed(1)}%</td></tr>`).join('')
        : '<tr><td colspan="5"><div class="empty">该区间没有数据，可点「填充演示数据」</div></td></tr>';
}

$('#btnExport').addEventListener('click', () => {
    const start = $('#rpStart').value || META.month;
    const end = $('#rpEnd').value || start;
    const fmt = $('#rpType').value;
    if (fmt === 'json') {
        window.location.href = `api/report?format=json&start=${start}&end=${end}`;
        toast('JSON 下载中…');
    } else {
        window.location.href = `api/report?format=csv&start=${start}&end=${end}`;
        toast('CSV 已开始下载');
    }
});

$('#btnPrint').addEventListener('click', () => window.print());

$('#btnDemo').addEventListener('click', async () => {
    if (!confirm('将追加约 7 个月的演示数据，确认继续？')) return;
    try {
        const r = await api('demo', {method: 'POST', body: {force: true}});
        toast('已生成 ' + r.added + ' 条演示记录');
        await reloadMetaMonths();
        renderReport();
    } catch (e) { toast(e.message); }
});

/* =========================================================
   账单导入（CSV）
   ========================================================= */
let IMP_TEXT = '';
let IMP_FILE = null;

$('#btnImpTpl').addEventListener('click', () => {
    const tpl = '日期,类型,分类,金额,备注\n2026-11-01,支出,餐饮,25.00,午饭\n2026-11-02,支出,交通,4.00,公交\n2026-11-05,收入,工资,3500.00,月薪\n';
    const blob = new Blob(['\uFEFF' + tpl], {type: 'text/csv;charset=utf-8'});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = '导入模板.csv';
    a.click();
    URL.revokeObjectURL(a.href);
    toast('模板已下载，可照着填');
});

$('#impFile').addEventListener('change', async e => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) { toast('文件超过 10MB，请拆分后再导入'); return; }
    try {
        IMP_FILE = file;
        IMP_TEXT = '';
        await previewImport(file.name);
    } catch (err) { toast(err.message); }
});

async function previewImport(name) {
    const box = $('#impOut');
    box.innerHTML = '<div class="loading">正在解析 ' + esc(name || '') + ' …</div>';
    let r;
    try {
        if (IMP_FILE) {
            const fd = new FormData();
            fd.append('file', IMP_FILE);
            fd.append('commit', 'false');
            r = await api('import', {method: 'POST', body: fd});
        } else {
            r = await api('import', {method: 'POST', body: {text: IMP_TEXT, commit: false}});
        }
    } catch (e) {
        box.innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
        return;
    }
    const rows = (r.rows || []).map(t => `<tr>
        <td>${esc(t.date)}</td>
        <td><span class="tag ${t.type === 1 ? 'inc' : 'exp'}">${t.type === 1 ? '收入' : '支出'}</span></td>
        <td>${esc(t.cat)}</td>
        <td class="num" style="color:${t.type === 1 ? '#12b886' : '#ff6b8a'}">${t.type === 1 ? '+' : '-'}${money(t.amount)}</td>
        <td>${esc(t.note || '')}</td></tr>`).join('');

    box.innerHTML = `
      <div class="imp-sum">
        <span class="pill ok">可导入 <b>${r.valid}</b> 条</span>
        <span class="pill ${r.duplicate ? 'warn' : ''}">重复跳过 <b>${r.duplicate}</b> 条</span>
        <span class="pill ${r.invalid ? 'bad' : ''}">无法识别 <b>${r.invalid}</b> 条</span>
        ${r.skipped ? `<span class="pill">不计收支/退款 <b>${r.skipped}</b> 条</span>` : ''}
        ${r.source === 'wechat' ? '<span class="pill ok">微信账单</span>' : ''}
      </div>
      ${rows ? `<div class="table-wrap" style="margin-top:12px;max-height:320px;overflow:auto">
        <table><thead><tr><th>日期</th><th>类型</th><th>分类</th><th class="num">金额</th><th>备注</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
        <div class="muted" style="margin-top:8px">仅预览前 50 条，确认后才是全量导入</div>` : ''}
      ${r.errors && r.errors.length ? `<div class="imp-err">${r.errors.map(esc).join('<br>')}</div>` : ''}
      <div style="margin-top:14px;display:flex;gap:10px">
        <button class="btn primary" id="btnImpGo" ${r.valid ? '' : 'disabled'}>确认导入 ${r.valid} 条</button>
        <button class="btn ghost" id="btnImpCancel">取消</button>
      </div>`;

    const btnGo = document.getElementById('btnImpGo');
    if (btnGo) btnGo.addEventListener('click', commitImport);
    const btnCancel = document.getElementById('btnImpCancel');
    if (btnCancel) btnCancel.addEventListener('click', () => {
        $('#impOut').innerHTML = '';
        $('#impFile').value = '';
        IMP_TEXT = '';
        IMP_FILE = null;
    });
}

async function commitImport() {
    const btn = document.getElementById('btnImpGo');
    if (btn) { btn.disabled = true; btn.textContent = '导入中…'; }
    try {
        let r;
        if (IMP_FILE) {
            const fd = new FormData();
            fd.append('file', IMP_FILE);
            fd.append('commit', 'true');
            r = await api('import', {method: 'POST', body: fd});
        } else {
            r = await api('import', {method: 'POST', body: {text: IMP_TEXT, commit: true}});
        }
        toast(r.msg || '导入完成');
        $('#impOut').innerHTML = `<div class="imp-done">✅ ${esc(r.msg)}<br>
          <span class="muted">新增 ${r.inserted} 条，跳过重复 ${r.duplicate} 条，无法识别 ${r.invalid} 条${r.skipped ? '，不计收支/退款 ' + r.skipped + ' 条' : ''}</span></div>`;
        $('#impFile').value = '';
        IMP_TEXT = '';
        IMP_FILE = null;
        HEAT_CACHE = {};
        await reloadMetaMonths();
        updateStreak();
        renderReport();
    } catch (e) { toast(e.message); }
}

/* =========================================================
   智能分析
   ========================================================= */
async function renderAI(force) {
    const sel = $('#aiMonth');
    fillMonths(sel, false);
    await runAnalysis(sel.value, force);
}
$('#aiMonth').addEventListener('change', () => runAnalysis($('#aiMonth').value));
$('#btnReanalyze').addEventListener('click', () => runAnalysis($('#aiMonth').value, true));

async function runAnalysis(month, force) {
    $('#aiInsights').innerHTML = '<div class="loading">正在分析…</div>';
    $('#aiSuggestions').innerHTML = '<div class="loading">正在分析…</div>';
    let d;
    try {
        d = await api('analysis?month=' + month + (force ? '&t=' + Date.now() : ''));
    } catch (e) {
        $('#aiInsights').innerHTML = '<div class="empty">' + esc(e.message) + '</div>';
        $('#aiSuggestions').innerHTML = '';
        return;
    }

    $('#aiScore').textContent = d.score;
    $('#aiLevel').textContent = d.level + ' · 财务健康分';
    drawScore($('#cHealth'), d.score, d.level);
    $('#aiEngine').textContent = d.engine || '规则引擎';

    const mt = d.metrics;
    $('#aiVerdict').textContent = verdict(d);
    $('#aiSub').textContent = `本月收入 ${money(mt.income)}、支出 ${money(mt.expense)}、结余 ${money(mt.balance)}；`
        + `数据统计到 ${monthLabel(month)} 第 ${mt.days} 天。`;

    // 指标卡
    const momCls = mt.expenseMoM > 0 ? 'c-red' : 'c-green';
    const srCls = mt.savingRate >= 30 ? 'c-green' : mt.savingRate < 10 ? 'c-red' : 'c-amber';
    const budCls = mt.budgetTotal <= 0 ? 'c-blue' : mt.budgetUsed >= 100 ? 'c-red' : mt.budgetUsed >= 80 ? 'c-amber' : 'c-green';
    $('#aiMetrics').innerHTML = `
      <div class="stat"><div class="k">储蓄率</div>
        <div class="v ${srCls}">${mt.savingRate.toFixed(1)}%</div>
        <div class="s">结余占收入的比重</div></div>
      <div class="stat"><div class="k">支出环比</div>
        <div class="v ${momCls}">${mt.expenseMoM >= 0 ? '+' : ''}${mt.expenseMoM.toFixed(1)}%</div>
        <div class="s">上月支出 ${money(mt.prevExpense)}</div></div>
      <div class="stat"><div class="k">预算执行</div>
        <div class="v ${budCls}">${mt.budgetTotal > 0 ? mt.budgetUsed.toFixed(0) + '%' : '未设置'}</div>
        <div class="s">${mt.budgetTotal > 0 ? '预算 ' + money(mt.budgetTotal) : '没有参照线'}</div></div>
      <div class="stat"><div class="k">最大支出分类</div>
        <div class="v" style="font-size:18px">${esc(mt.topCat)}</div>
        <div class="s">占比 ${mt.topShare.toFixed(1)}%</div></div>`;

    // 洞察
    const ins = d.insights || [];
    $('#aiInsightCount').textContent = '共 ' + ins.length + ' 条';
    $('#aiInsights').innerHTML = ins.map(i => `
      <div class="insight ${esc(i.level)}">
        <div class="dot"></div>
        <div>
          <div class="tt">${esc(i.title)}</div>
          <div class="tx">${esc(i.text)}</div>
        </div>
      </div>`).join('') || '<div class="empty">暂无洞察</div>';

    // 建议
    const sug = d.suggestions || [];
    $('#aiSuggestions').innerHTML = sug.length ? sug.map((s, i) => `
      <div class="sug">
        <div class="idx">${i + 1}</div>
        <div>
          <div class="st">${esc(s.title)}</div>
          <div class="sd">${esc(s.detail)}</div>
          <div class="se">${esc(s.effect)}</div>
        </div>
      </div>`).join('') : '<div class="empty">本月暂无可执行建议，先按下方说明补足数据</div>';

    // 大模型解读
    if (d.aiText) {
        $('#aiTextCard').style.display = '';
        $('#aiText').textContent = d.aiText;
    } else {
        $('#aiTextCard').style.display = 'none';
    }

    // 模拟器：默认选本月花钱最多的分类
    initSimCat();
    if (d.metrics && d.metrics.topCat && META.cats.expense.indexOf(d.metrics.topCat) >= 0) {
        $('#simCat').value = d.metrics.topCat;
    }
    runSim();
}

function verdict(d) {
    const s = d.score;
    if (s >= 85) return '财务状况优秀，结构健康，继续保持';
    if (s >= 70) return '整体良好，有个别项可以再优化';
    if (s >= 55) return '存在需要注意的问题，建议按下方建议调整';
    return '本月财务压力较大，优先处理超支项';
}

/* 键盘 Esc 关闭弹窗 */
document.addEventListener('keydown', e => {
    const dlg = $('#editDialog');
    if (e.key === 'Escape' && dlg.open) dlg.close();
});

boot();

/* =========================================================
   互动功能：主题切换 / 连续打卡 / 一句话记账 / 模板
   ========================================================= */
const THEME_KEY = 'finance_theme';

function applyTheme(dark, silent) {
    document.body.classList.toggle('dark', dark);
    const btn = $('#btnTheme');
    if (btn) btn.textContent = dark ? '☀️' : '🌙';
    try { localStorage.setItem(THEME_KEY, dark ? 'dark' : 'light'); } catch (e) {}
    if (!silent && META.month) setView(VIEW);
}

function initTheme() {
    let saved = '';
    try { saved = localStorage.getItem(THEME_KEY) || ''; } catch (e) {}
    const param = new URLSearchParams(location.search).get('theme');
    const dark = param ? param === 'dark' : saved ? saved === 'dark' : false;
    applyTheme(dark, true);
    $('#btnTheme').addEventListener('click', () => {
        applyTheme(!document.body.classList.contains('dark'));
        toast(document.body.classList.contains('dark') ? '已切换到深色模式' : '已切换到浅色模式');
    });
}

function updateStreak() {
    const badge = $('#streakBadge');
    const n = META.streak || 0;
    badge.textContent = (META.todayDone ? '🔥 连续 ' : '⏳ 待记 ') + n + ' 天';
    badge.title = META.todayDone ? '今天已记账，连续 ' + n + ' 天' : '今天还没记，昨天起已连续 ' + n + ' 天';
    if (n >= 7) badge.textContent = '🏅 ' + (META.todayDone ? '连续 ' : '待记 ') + n + ' 天';
}

/* =========================================================
   一句话记账
   ========================================================= */
let QUICK_RESULT = null;

async function parseQuick(text) {
    if (!text.trim()) { toast('先说一句，比如「午饭25」'); return; }
    try {
        const r = await api('quick', {method: 'POST', body: {text}});
        if (!r.ok) { toast(r.msg || '没识别出金额'); return; }
        QUICK_RESULT = r.parsed;
        const box = $('#quickResult');
        box.style.display = 'flex';
        $('#qrTag').textContent = r.parsed.type === 1 ? '收入' : '支出';
        $('#qrTag').className = 'tag ' + (r.parsed.type === 1 ? 'inc' : 'exp');
        $('#qrCat').textContent = r.parsed.cat;
        $('#qrAmount').textContent = money(r.parsed.amount);
        $('#qrNote').textContent = r.parsed.note ? '· ' + r.parsed.note : '';
        $('#qrDate').textContent = r.parsed.date;
        $('#btnQuickSave').textContent = '确认记账（' + (r.confidence === '高' ? '识别准确' : '请核对') + '）';
    } catch (e) { toast(e.message); }
}

$('#btnQuick').addEventListener('click', () => parseQuick($('#quickText').value));
$('#quickText').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); parseQuick($('#quickText').value); }
});
$('#btnQuickCancel').addEventListener('click', () => {
    QUICK_RESULT = null;
    $('#quickResult').style.display = 'none';
    $('#quickText').value = '';
    $('#quickText').focus();
});
$('#btnQuickSave').addEventListener('click', async () => {
    if (!QUICK_RESULT) return;
    try {
        await api('tx', {method: 'POST', body: QUICK_RESULT});
        toast('已记账：' + QUICK_RESULT.cat + ' ' + money(QUICK_RESULT.amount));
        $('#quickResult').style.display = 'none';
        $('#quickText').value = '';
        QUICK_RESULT = null;
        await reloadMetaMonths();
        updateStreak();
        HEAT_CACHE = {};
        renderList();
    } catch (e) { toast(e.message); }
});

const TEMPLATES = [
    {label: '早餐', text: '早餐8元'},
    {label: '公交', text: '公交2元'},
    {label: '奶茶', text: '奶茶15元'},
    {label: '外卖', text: '外卖25元'},
    {label: '打车', text: '打车18元'},
    {label: '房租', text: '房租1200元'},
    {label: '发工资', text: '发工资3500'}
];

function renderTemplates() {
    $('#templateChips').innerHTML = TEMPLATES
        .map(t => `<button type="button" class="chip" data-text="${esc(t.text)}">+ ${esc(t.label)}</button>`).join('');
}

$('#templateChips').addEventListener('click', e => {
    const chip = e.target.closest('.chip');
    if (!chip) return;
    $('#quickText').value = chip.dataset.text;
    parseQuick(chip.dataset.text);
});

/* =========================================================
   支出日历热力图
   ========================================================= */
let HEAT_MONTH = '';
let HEAT_ROWS = [];

async function renderHeat(st, month) {
    const first = new Date(month + '-01T00:00:00');
    const startWeek = first.getDay();          // 0=周日
    const days = st.daysTotal;
    const max = Math.max(1, ...st.daily.map(d => d.amount));

    const weekHtml = ['日','一','二','三','四','五','六'].map(w => `<span>${w}</span>`).join('');
    $('#heatWeek').innerHTML = weekHtml;

    let html = '';
    for (let i = 0; i < startWeek; i++) html += '<div class="cell empty"></div>';
    st.daily.forEach(d => {
        const ratio = d.amount / max;
        let cls = 'h0';
        if (d.amount > 0) cls = ratio >= 0.75 ? 'h4' : ratio >= 0.5 ? 'h3' : ratio >= 0.25 ? 'h2' : 'h1';
        const today = (month + '-' + pad2(d.d)) === META.today ? ' today' : '';
        html += `<div class="cell ${cls}${today}" data-day="${d.d}" title="${month}-${pad2(d.d)} 支出 ${money(d.amount)}">
            <span class="d">${d.d}</span><span class="amt">${d.amount > 0 ? Math.round(d.amount) : ''}</span></div>`;
    });
    $('#heatmap').innerHTML = html;
}

let HEAT_CACHE = {};
async function showDay(month, day) {
    const key = month + '-' + pad2(day);
    try {
        if (!HEAT_CACHE[month]) HEAT_CACHE[month] = (await api('tx?month=' + month)).rows;
        const rows = HEAT_CACHE[month].filter(t => t.date === key);
        const box = $('#dayDetail');
        if (!rows.length) {
            box.innerHTML = `<div class="dd-head"><b>${key}</b><span class="muted">这天没有记录</span></div>`;
            return;
        }
        const exp = rows.filter(t => t.type === 2).reduce((a, t) => a + t.amount, 0);
        const inc = rows.filter(t => t.type === 1).reduce((a, t) => a + t.amount, 0);
        box.innerHTML = `<div class="dd-head"><b>${key}</b>
            <span class="muted">支出 ${money(exp)} · 收入 ${money(inc)} · ${rows.length} 笔</span></div>` +
            rows.map(t => `<div class="dd-item"><span>${esc(t.cat)} ${t.note ? '<span class="muted">' + esc(t.note) + '</span>' : ''}</span>
              <span style="color:${t.type === 1 ? '#12b886' : '#ff6b8a'}">${t.type === 1 ? '+' : '-'}${money(t.amount)}</span></div>`).join('');
    } catch (e) { toast(e.message); }
}

$('#heatmap').addEventListener('click', e => {
    const cell = e.target.closest('.cell[data-day]');
    if (!cell) return;
    showDay($('#statsMonth').value, Number(cell.dataset.day));
});

/* =========================================================
   预算模拟器
   ========================================================= */
async function initSimCat() {
    const sel = $('#simCat');
    if (sel.options.length === META.cats.expense.length) return;
    sel.innerHTML = META.cats.expense.map(c => `<option>${esc(c)}</option>`).join('');
}

async function runSim() {
    const month = $('#aiMonth').value || META.month;
    const cat = $('#simCat').value;
    const cut = $('#simCut').value;
    $('#simCutLabel').textContent = cut + '%';
    try {
        const s = await api(`simulate?month=${month}&cat=${encodeURIComponent(cat)}&cut=${cut}`);
        if (s.catAmount <= 0) {
            $('#simOut').innerHTML = `<div class="empty">本月「${esc(cat)}」还没有支出，换一个分类试试</div>`;
            return;
        }
        const scoreUp = s.newScore - s.oldScore;
        const deltaColor = scoreUp > 0 ? '#12b886' : (scoreUp < 0 ? '#ff6b8a' : '#7a8394');
        $('#simOut').innerHTML = `
          <div class="sim-grid">
            <div class="sim-card"><div class="k">本月支出</div>
              <div class="v">${money(s.oldExpense)} → ${money(s.newExpense)}</div>
              <div class="sim-arrow">省下 ${money(s.saved)}</div></div>
            <div class="sim-card"><div class="k">储蓄率</div>
              <div class="v">${s.oldSavingRate.toFixed(1)}% → ${s.newSavingRate.toFixed(1)}%</div>
              <div class="sim-arrow">+${(s.newSavingRate - s.oldSavingRate).toFixed(1)} 个百分点</div></div>
            <div class="sim-card"><div class="k">预算执行</div>
              <div class="v">${s.oldBudgetUsed.toFixed(0)}% → ${s.newBudgetUsed.toFixed(0)}%</div>
              <div class="sim-arrow">${s.newBudgetUsed >= 100 ? '仍在超支' : (s.newBudgetUsed >= 80 ? '进入预警区' : '回到安全区')}</div></div>
            <div class="sim-card"><div class="k">健康分</div>
              <div class="v" style="color:${deltaColor}">${s.oldScore} → ${s.newScore}</div>
              <div class="sim-arrow" style="color:${deltaColor}">${scoreUp >= 0 ? '+' : ''}${scoreUp} 分 · ${s.newLevel}</div></div>
          </div>
          <div class="muted" style="margin-top:10px">若长期保持，12 个月可多存 ${money(s.yearSaving)}（仅为数学推演，不改变真实数据）</div>`;
    } catch (e) { toast(e.message); }
}

const debouncedSim = debounce(runSim, 300);
$('#simCut').addEventListener('input', () => {
    $('#simCutLabel').textContent = $('#simCut').value + '%';
    debouncedSim();
});
$('#simCat').addEventListener('change', () => runSim());

/* =========================================================
   快捷键：Ctrl+Enter 快速保存当前表单
   ========================================================= */
document.addEventListener('keydown', e => {
    if (e.ctrlKey && e.key === 'Enter') {
        if (VIEW === 'record') {
            e.preventDefault();
            if ($('#quickResult').style.display !== 'none') {
                $('#btnQuickSave').click();
            } else {
                $('#txForm').requestSubmit();
            }
        }
    }
});

/* =========================================================
   AI 财务助手（悬浮对话）
   ========================================================= */
const CHAT_HISTORY = [];
let CHAT_GREETED = false;

function chatPush(role, text, cls) {
    const box = $('#chatMsgs');
    const div = document.createElement('div');
    div.className = 'cmsg ' + cls;
    div.textContent = text;
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
    return div;
}

function chatOpen() {
    $('#chatPanel').classList.add('on');
    if (!CHAT_GREETED) {
        CHAT_GREETED = true;
        chatPush('bot', '你好，我是你的记账助手 👋\n我可以直接读你的账目回答问题，比如「这个月花了多少」「哪里花得最多」「怎么省」。', 'bot');
    }
    setTimeout(() => $('#chatInput').focus(), 60);
}

$('#btnChat').addEventListener('click', () => {
    const panel = $('#chatPanel');
    if (panel.classList.contains('on')) panel.classList.remove('on');
    else chatOpen();
});
$('#chatClose').addEventListener('click', () => $('#chatPanel').classList.remove('on'));

$('#chatQuick').addEventListener('click', e => {
    const b = e.target.closest('button[data-q]');
    if (b) sendChat(b.dataset.q);
});

$('#chatForm').addEventListener('submit', e => {
    e.preventDefault();
    const text = $('#chatInput').value.trim();
    if (text) sendChat(text);
});

async function sendChat(text) {
    $('#chatInput').value = '';
    chatPush('me', text, 'me');
    CHAT_HISTORY.push({role: 'user', content: text});
    const typing = chatPush('bot', '正在算…', 'bot typing');

    try {
        const r = await api('chat', {
            method: 'POST',
            body: {message: text, history: CHAT_HISTORY.slice(-6)}
        });
        typing.remove();
        chatPush('bot', r.reply, 'bot');
        CHAT_HISTORY.push({role: 'assistant', content: r.reply});
        $('#chatSrc').textContent = r.source === 'llm' ? '大模型 + 本月账目' : '规则引擎 + 本月账目';
    } catch (e) {
        typing.remove();
        chatPush('bot', '抱歉，没连上：' + e.message, 'bot');
    }
}

/* =========================================================
   强制存款模式
   ========================================================= */
let FORCE = null;
const FV_POOL = {vault: '存款库', free: '自由消费库'};
const FV_KIND = {deposit: '存入', shrink: '弹性收缩', settle: '结算沉淀', reward: '达标抽奖',
                 rewardBack: '抽奖余额退回', goal: '目标扣款', spend: '自由消费',
                 withdraw: '支取存款', undo: '撤销冲回'};

async function renderForce() {
    let d;
    try { d = await api('force?month=' + META.month); } catch (e) { toast(e.message); return; }
    applyForce(d);
}

function applyForce(d) {
    FORCE = d;
    try { paintForce(d); } catch (e) { toast(e.message); }
}

function paintForce(d) {
    $('#fvMonthLabel').textContent = monthLabel(d.month);
    $('#fvVault').textContent = money(d.vault);
    $('#fvFree').textContent = money(d.free);
    $('#fvFreeBal').textContent = '余额 ' + money(d.free);
    $('#fvTarget').textContent = d.target > 0 ? money(d.target) : '未设置';
    $('#fvDeposit').textContent = money(d.deposit);
    const prog = d.target > 0 ? Math.min(100, d.deposit / d.target * 100) : 0;
    $('#fvDepositS').textContent = d.target > 0
        ? '进度 ' + prog.toFixed(0) + '% · 目标 ' + money(d.target)
        : '还没设置目标';
    const ti = $('#fvTargetInput');
    if (document.activeElement !== ti) ti.value = d.target > 0 ? d.target : '';

    paintForceBanner(d);
    paintForceHabit(d);
    paintForceSplit(d);
    paintForceBuckets(d);
    paintForceSettle(d);
    paintForceGoal(d);
    paintForceLog(d);
    syncGoalForm();
}

// 金额目标不需要名称、也不谈分期；物品目标才显示这两项
function syncGoalForm() {
    const money = $('#fvGoalKind').value === 'money';
    $('#fvGoalNameWrap').style.display = money ? 'none' : '';
    $('#fvGoalPeriodsWrap').style.display = money ? 'none' : '';
}

function paintForceBanner(d) {
    const bn = $('#fvBanner');
    const p = d.plan;
    const gp = d.goalPay ? '<br>🎯 心愿目标：' + esc(d.goalPay.note) : '';
    if (p && p.settled && p.reward > 0) {
        bn.className = 'banner show warn';
        bn.innerHTML = '🎉 <b>' + monthLabel(p.month) + ' 达标抽奖成功</b><br>存款库扣 100 元 → 抽到 '
            + money(p.reward) + ' 进自由消费库，剩下 ' + money(100 - p.reward)
            + ' 已退回存款库。<br>净效果：存款库 −' + money(p.reward) + '、自由消费库 +' + money(p.reward)
            + '（两边合计不变，钱只是从存款库挪到了自由库）；本月净存款 ' + money(p.net) + '。' + gp;
        return;
    }
    if (p && p.settled) {
        bn.className = 'banner show warn';
        bn.innerHTML = '✅ 本月已结算：本月净存款 <b>' + money(p.net) + '</b>，存款库现在 <b>'
            + money(d.vault) + '</b>。' + gp
            + (d.noBase ? '<br>本月还没有历史消费基准（额度先按本月实际支出算），超支没有从存款库扣。' : '');
        return;
    }
    if (p && p.canReward) {
        bn.className = 'banner show warn';
        bn.innerHTML = '🎯 <b>现在结算就能触发抽奖</b><br>本月已存 ' + money(d.deposit)
            + '，达到「目标 ' + money(d.target) + ' + 100」。结算后从存款库扣 100 元，随机 1~100 元进自由消费库。';
        return;
    }
    if (d.target > 0 && d.deposit < d.target) {
        bn.className = 'banner show warn';
        bn.innerHTML = '⏳ <b>本月目标还差 ' + money(d.target - d.deposit) + '</b><br>目标 '
            + money(d.target) + '，已存 ' + money(d.deposit) + '。';
        return;
    }
    bn.className = 'banner';
    bn.innerHTML = '';
}

function paintForceHabit(d) {
    const h = d.habit;
    const range = h.months.length
        ? monthLabel(h.months[0]) + ' ~ ' + monthLabel(h.months[h.months.length - 1])
        : '暂无历史账目';
    $('#fvHabitHint').innerHTML = '习惯分析 · ' + range + '（' + h.count + ' 个月有记录）：'
        + '月均支出 <b>' + money(h.expenseAvg) + '</b> ＝ 生存型 ' + money(h.avg.must)
        + ' / 生活型 ' + money(h.avg.life) + ' / 成长型 ' + money(h.avg.grow)
        + '；月均可存 <b>' + money(h.capacity) + '</b>；'
        + '弹性收缩基准 ＝ 学习类月均 ' + money(h.studyAvg) + ' × 10% ＝ <b>' + money(h.elasticity) + '</b>。';
    $('#fvElasticHint').textContent = '每种方式都能向下收缩 0 ~ ' + money(h.elasticity)
        + '（学习类月均的 10%；没有学习支出时按 1% 月均支出兜底，最低 ¥5）';
    if (h.elasticity < 10) {
        $('#fvElasticHint').textContent += '。你近 3 个月学习类支出几乎为 0，所以上限只有兜底的那 '
            + money(h.elasticity) + '；想让它变大，就在「记一笔」里记几笔学习类支出';
    }
    if (!h.months.length) {
        $('#fvHabitHint').innerHTML += '<br><span class="muted">本月还没有历史基准：三种方式额度先按本月实际支出算，'
            + '所以本月不算超支、不会扣存款库；下个月起按前 3 个月真实消费算。</span>';
    }
}

function paintForceSplit(d) {
    const box = $('#fvSplit');
    if (!d.plan || d.deposit <= 0) { box.innerHTML = ''; return; }
    const total = d.buckets.reduce((a, b) => a + b.alloc, 0) || d.deposit;
    box.innerHTML = d.buckets.map(b => `<div class="sp">${esc(b.name)} 分到
        <b>${money(b.alloc)}</b><i>占 ${(b.alloc / total * 100).toFixed(1)}% · 本月固定额度 ${money(b.base)}</i></div>`).join('')
        + `<div class="sp">本月存入
        <b>${money(d.deposit)}</b><i>全额已进存款库，合计 ${money(total)} / ${money(d.deposit)}</i></div>`;
}

function paintForceBuckets(d) {
    const locked = !!(d.plan && d.plan.settled);
    $('#fvBuckets').innerHTML = d.buckets.map(b => {
        const pct = b.ceiling > 0 ? Math.min(100, b.spent / b.ceiling * 100) : (b.spent > 0 ? 100 : 0);
        const cls = b.over > 0 ? 'over' : (pct >= 80 ? 'warn' : '');
        const tag = b.over > 0 ? 'bad' : (pct >= 80 ? 'warn' : 'ok');
        const tagText = b.over > 0 ? '超支' : (pct >= 80 ? '接近上限' : '正常');
        return `<div class="bucket">
          <div class="bk-head"><b>${esc(b.name)}</b><span class="fv-tag ${tag}">${tagText}</span></div>
          <div class="bk-amt ${b.over > 0 ? 'c-red' : ''}">${money(b.base)}</div>
          <div class="bk-sub">固定额度 · ${esc(b.cats.join(' / '))}</div>
          <div class="bk-sub">弹性可收缩 ${money(b.elastic)}${b.shrink > 0 ? ' · 已收缩 ' + money(b.shrink) : ''}</div>
          <div class="bar ${cls}"><div style="width:${pct}%"></div></div>
          <div class="bk-row"><span>已花 ${money(b.spent)}</span>
            <span style="color:${b.over > 0 ? '#ff6b8a' : '#12b886'}">${b.over > 0 ? '超 ' + money(b.over) : '结余 ' + money(b.left)}</span></div>
          <div class="bk-row"><span>本月可用 ${money(b.ceiling)}</span><span>${b.alloc > 0 ? '存款拆分 ' + money(b.alloc) : ''}</span></div>
          <div class="bk-shrink">
            <div class="lab"><span>弹性收缩额度</span><span id="fvShrinkLab-${b.key}">${money(b.shrink)}</span></div>
            <input type="range" min="0" max="${b.elastic.toFixed(2)}" step="1" value="${b.shrink}"
                   data-shrink="${b.key}" ${(locked || b.elastic <= 0) ? 'disabled' : ''}>
            <div class="shrink-hint">${locked
                ? '本月已结算，额度已锁定 → 想调先点「③ 月度结算」里的「撤销结算」，或等下个月'
                : (b.elastic <= 0
                    ? '这个月没有可收缩的空间（收缩上限是 0）'
                    : '往右拖 = 这几类本月主动少花这么多，拖多少就立刻锁多少进存款库，结算时算作多存'
                      + (d.noBase ? '（本月还没有历史基准，可用额度仍按实际支出算，收缩不会让你「看起来超支」）' : ''))}</div>
          </div>
        </div>`;
    }).join('');
}

function paintForceSettle(d) {
    const p = d.plan;
    const box = $('#fvSettle');
    if (!p) {
        $('#fvSettleState').textContent = '还没存钱';
        box.innerHTML = '<div class="empty">先在上面存一笔，系统才会生成本月这张单</div>';
        return;
    }
    const shrink = d.buckets.reduce((a, b) => a + b.shrink, 0);
    const left = d.buckets.reduce((a, b) => a + b.left, 0);
    const over = d.buckets.reduce((a, b) => a + b.over, 0);
    const credit = left - over;
    const net = p.previewNet || 0;
    const hit = !!p.canReward;                       // 以后端判定为准
    const need = d.target > 0 ? d.target + 100 : 0;
    const cond = d.target > 0
        ? '抽奖条件：本月存入 ≥ 目标 ' + money(d.target) + ' + 100 ＝ ' + money(need)
          + '（当前已存 ' + money(d.deposit) + '）'
          + (p.settled
              ? (p.reward > 0 ? ' · 本月已抽到 ' + money(p.reward) : ' · 本月没触发抽奖')
              : (hit ? ' · 已满足 ✅' : ' · 还差 ' + money(Math.max(0, need - d.deposit))))
        : '还没设目标：先在上面保存一个每月目标，存够「目标 + 100」才能抽奖';
    $('#fvSettleState').textContent = p.settled ? '已结算' : '未结算';
    box.innerHTML = `
      <div class="fv-settle-grid">
        <div class="sc"><div class="k">本月存入</div><div class="v">${money(d.deposit)}</div></div>
        <div class="sc"><div class="k">弹性收缩多存</div><div class="v c-green">+${money(shrink)}</div></div>
        <div class="sc"><div class="k">各方式结余</div><div class="v c-green">+${money(left)}</div></div>
        <div class="sc"><div class="k">各方式超支</div><div class="v ${over > 0 ? 'c-red' : ''}">-${money(over)}</div></div>
        <div class="sc"><div class="k">净存款${p.settled ? '（已结算）' : '（预估）'}</div>
          <div class="v ${net >= 0 ? 'c-green' : 'c-red'}">${money(net)}</div></div>
      </div>
      <div class="fv-settle-note">
        ${p.settled
          ? `本次结算对存款库的影响：结余 <b>+${money(left)}</b>、超支 <b>-${money(over)}</b>${p.reward > 0
              ? `、抽奖先从存款库扣 <b>¥100.00</b>（抽到 ${money(p.reward)}，没用掉的 ${money(100 - p.reward)} 已退回存款库）`
              : ''}；
             存款库现在 <b>${money(d.vault)}</b>。`
            + (p.reward > 0 ? `<br>抽奖的净效果：存款库 <b>-${money(p.reward)}</b>、自由消费库 <b>+${money(p.reward)}</b>，
                两个库加起来没有减少（钱从存款库挪到自由库），不是把 100 元扣没了。` : '')
          : `点「结算本月」后：存款库 <b>${money(p.vaultNow)}</b> → <b>${money(p.vaultAfter)}</b>
             （${hit ? '抽奖先扣 ¥100，' : ''}加结余 +${money(left)}、减超支 -${money(over)}）。`
            + (hit ? ' 抽到多少只会挪走多少，剩下的部分会自动退回存款库，所以实际只少 ¥1~100。' : '')
            + ' 结算不是把存款库清零，只把「没花完的额度」补进去、「超支」扣出来。'}
        ${d.noBase ? '<br>本月还没有历史消费基准（三种方式额度先按本月实际支出算），所以没有超支、不扣存款库；下个月起按前 3 个月的真实消费来算。' : ''}
        ${d.goal && !p.settled ? `<br>${d.goal.periods >= 2 && !d.goal.fullOnly
            ? '结算后还会为目标「' + esc(d.goal.name) + '」扣一期 ' + money(d.goal.price / d.goal.periods)
              + '（第 ' + (d.goal.paidPeriods + 1) + ' / ' + d.goal.periods + ' 期），钱从存款库出。'
            : '结算后如果存款库够，会一次性为目标「' + esc(d.goal.name) + '」付清 '
              + money(d.goal.price - d.goal.paid) + '，钱从存款库出。'}` : ''}
      </div>
      <div class="fv-settle-actions">
        ${p.settled
            ? '<button class="btn ghost sm" id="btnFvUnsettle">撤销结算</button>'
            : '<button class="btn primary" id="btnFvSettle">结算本月</button>'}
        <span class="muted">${cond}</span>
      </div>`;
}

function paintForceGoal(d) {
    const box = $('#fvGoal');
    const g = d.goal;
    if (!g) {
        box.innerHTML = '<div class="empty">还没有目标：物品目标填「名称 + 价格」，金额目标只填金额；'
            + '系统按你选的期数（也可以选不分期）算每月存多少。</div>';
        return;
    }
    const rec = g.recommend || {};
    const cls = ['full', 'installment'].indexOf(rec.mode) >= 0 ? rec.mode : '';
    const eta = g.fullMonths === null ? '暂无法估算'
        : (g.fullMonths === 0 ? '已达成' : g.fullMonths + ' 个月（约 ' + g.eta + '）');
    box.innerHTML = `
      <div class="fv-goal-head">
        <div>
          <div class="gname">${esc(g.name)}
            <span class="fv-tag ${g.kind === 'item' ? 'warn' : 'ok'}">${g.kind === 'item' ? '物品目标' : '金额目标'}</span>
            ${g.kind === 'item' ? '<span class="fv-tag ' + (g.fullOnly ? 'ok' : 'warn') + '">'
                + (g.fullOnly ? '不分期' : g.periods + ' 期') + '</span>' : ''}</div>
          <div class="gprice">价格 ${money(g.price)}${g.paid > 0
              ? ' · 已付 ' + money(g.paid) + (g.periods >= 2 ? '（已还 ' + g.paidPeriods + ' / ' + g.periods + ' 期）' : '（全款已付）')
              : ''} · 存款库 ${money(g.vault)} · 还差 ${money(g.remaining)}</div>
        </div>
        <div class="fv-goal-btns">
          <button class="btn primary sm" id="btnFvGoalBuy">直接购买</button>
          <button class="btn ghost sm" id="btnFvGoalDone">结束目标</button>
        </div>
      </div>
      <div class="fv-goal-progress">
        <div class="lab"><span>存钱进度</span><span>${g.progress.toFixed(1)}%</span></div>
        <div class="bar"><div style="width:${Math.min(100, g.progress)}%"></div></div>
        <div class="muted" style="margin-top:6px">每月可存 ${money(g.power)} · 按当前速度预计 ${eta}</div>
      </div>
      <div class="fv-rec ${cls}">
        <div class="rt">${esc(rec.title || '')}</div>
        <div class="rd">${esc(rec.detail || '')}</div>
      </div>
      <div style="margin-top:16px">
        <div class="muted" style="margin-bottom:6px">系统给的存钱方法</div>
        ${(g.methods || []).map(mt => `<div class="fv-method">
            <div class="mt">${esc(mt.title)}</div>
            <div class="md">${esc(mt.detail)}</div>
            <div class="me">${esc(mt.effect)}</div>
          </div>`).join('')}
      </div>`;
}

function paintForceLog(d) {
    const tb = $('#fvLogTable tbody');
    tb.innerHTML = (d.logs || []).length ? d.logs.map(l => `<tr>
        <td class="muted">${esc(String(l.ts).slice(5, 16))}</td>
        <td>${esc(FV_POOL[l.pool] || l.pool)}</td>
        <td>${esc(FV_KIND[l.kind] || l.kind)}</td>
        <td class="num" style="color:${l.amount >= 0 ? '#12b886' : '#ff6b8a'}">
          ${l.amount >= 0 ? '+' : '-'}${money(Math.abs(l.amount))}</td>
        <td class="muted">${esc(l.note)}</td>
      </tr>`).join('') : '<tr><td colspan="5"><div class="empty">还没有流水</div></td></tr>';
}

async function fvPost(path, body, okMsg) {
    try {
        const r = await api(path, {method: 'POST', body: Object.assign({month: META.month}, body)});
        if (r && r.overview) applyForce(r.overview);
        if (okMsg) toast(okMsg);
        return r;
    } catch (e) {
        toast(e.message);
        return null;
    }
}

$('#btnFvTarget').addEventListener('click', async () => {
    const v = parseFloat($('#fvTargetInput').value);
    if (!isFinite(v) || v < 0) { toast('先填一个目标金额'); return; }
    await fvPost('force/target', {target: v}, '目标已保存：' + money(v));
});

$('#btnFvDeposit').addEventListener('click', async () => {
    const t = parseFloat($('#fvTargetInput').value);
    if (isFinite(t) && t >= 0 && Math.abs(t - (FORCE ? FORCE.target : 0)) > 0.001) {
        await fvPost('force/target', {target: t}, null);
    }
    // 存入金额必须自己填：空着或 0 都直接拦住，绝不拿目标金额顶替
    const raw = ($('#fvDepositInput').value || '').trim();
    const amt = parseFloat(raw);
    if (!raw || !isFinite(amt) || amt <= 0) { toast('先填要存入的金额（大于 0）'); return; }
    const r = await fvPost('force/deposit', {amount: amt},
        '已存入 ' + money(amt) + '，已按消费结构分配，并同步记一笔支出');
    if (r) {
        $('#fvDepositInput').value = '';
        try { META = await api('meta'); refreshCatSelect(); } catch (e) {}
    }
});

$('#fvBuckets').addEventListener('input', e => {
    const s = e.target.closest('input[data-shrink]');
    if (!s) return;
    const lab = document.getElementById('fvShrinkLab-' + s.dataset.shrink);
    if (lab) lab.textContent = money(parseFloat(s.value) || 0);
});

$('#fvBuckets').addEventListener('change', async e => {
    const s = e.target.closest('input[data-shrink]');
    if (!s) return;
    const v = parseFloat(s.value) || 0;
    await fvPost('force/shrink', {bucket: s.dataset.shrink, shrink: v},
        '弹性收缩已更新：' + money(v));
});

$('#fvSettle').addEventListener('click', async e => {
    if (e.target.closest('#btnFvSettle')) {
        if (!confirm('确认结算本月？结算后本月额度不能再调整。')) return;
        const r = await fvPost('force/settle', {}, null);
        if (!r) return;
        const gmsg = r.goalPay && r.goalPay.paid > 0 ? '；目标已从存款库扣 ' + money(r.goalPay.paid) : '';
        if (r.hit) {
            toast('🎉 达标！随机 ' + money(r.reward) + ' 已进入自由消费库' + gmsg);
        } else {
            toast('已结算，净存款 ' + money(r.net) +
                (r.target > 0 ? '（离抽奖还差 ' + money(Math.max(0, r.target + 100 - r.net)) + '）' : '') + gmsg);
        }
    }
    if (e.target.closest('#btnFvUnsettle')) {
        if (!confirm('撤销结算？会冲回本次结算和抽奖流水。')) return;
        await fvPost('force/unsettle', {}, '已撤销结算');
    }
});

$('#btnFvGoal').addEventListener('click', async () => {
    const kind = $('#fvGoalKind').value;
    const name = $('#fvGoalName').value.trim() || (kind === 'item' ? '心愿物品' : '存款目标');
    const price = parseFloat($('#fvGoalPrice').value);
    const pv = parseInt($('#fvGoalPeriods').value, 10);
    const periods = isFinite(pv) ? pv : 0;
    if (!isFinite(price) || price <= 0) { toast('先填目标金额 / 价格'); return; }
    const r = await fvPost('force/goal', {kind, name, price, periods},
        kind === 'money' ? '方案已生成'
            : (periods > 0 ? '方案已生成：分 ' + periods + ' 期' : '方案已生成：不分期，攒够一次付清'));
    if (r) $('#fvGoalName').value = '';
});

$('#fvGoalKind').addEventListener('change', syncGoalForm);

$('#fvGoal').addEventListener('click', async e => {
    if (e.target.closest('#btnFvGoalBuy')) {
        if (!FORCE || !FORCE.goal) return;
        const g = FORCE.goal;
        const need = Math.max(0, g.price - g.paid);
        if (g.vault + 1e-6 < need) {
            toast('目标未达到：存款库 ' + money(g.vault) + '，还差 ' + money(need - g.vault));
            return;
        }
        if (!confirm('直接购买「' + g.name + '」？会从存款库一次扣除 ' + money(need) + '，目标随即结束。')) return;
        try {
            const r = await api('force/goal/buy', {method: 'POST', body: {month: META.month}});
            if (r.overview) applyForce(r.overview);
            toast('已购买：存款库扣 ' + money(r.paid || need) + '，目标已完成');
        } catch (err) { toast(err.message); }
        return;
    }
    if (!e.target.closest('#btnFvGoalDone')) return;
    if (!FORCE || !FORCE.goal) return;
    if (!confirm('结束当前目标？之后可以重新建一个。')) return;
    try {
        const r = await api('force/goal?id=' + FORCE.goal.id,
            {method: 'DELETE', body: {month: META.month}});
        if (r.overview) applyForce(r.overview);
        toast('目标已结束');
    } catch (err) { toast(err.message); }
});

$('#btnFvSpend').addEventListener('click', async () => {
    const amt = parseFloat($('#fvSpendAmt').value);
    if (!isFinite(amt) || amt <= 0) { toast('先填要花的金额'); return; }
    const r = await fvPost('force/free',
        {amount: amt, note: $('#fvSpendNote').value.trim()}, '已记自由消费 ' + money(amt));
    if (r) { $('#fvSpendAmt').value = ''; $('#fvSpendNote').value = ''; }
});

$('#btnFvWithdraw').addEventListener('click', async () => {
    const amt = parseFloat($('#fvWithdrawAmt').value);
    if (!isFinite(amt) || amt <= 0) { toast('先填要支取的金额'); return; }
    if (!confirm('从存款库支取 ' + money(amt) + '？')) return;
    const r = await fvPost('force/withdraw',
        {amount: amt, note: $('#fvWithdrawNote').value.trim()}, '已支取 ' + money(amt));
    if (r) { $('#fvWithdrawAmt').value = ''; $('#fvWithdrawNote').value = ''; }
});

$('#btnFvFreeReset').addEventListener('click', () => renderForce());


/* =========================================================
   用户管理 / 我的账号
   ========================================================= */
function paintWho() {
    const u = ME || {};
    const role = u.roleText || ROLE_TEXT[u.role] || '普通用户';
    $('#whoAvatar').textContent = isAdmin() ? '🛡️' : '👤';
    $('#whoName').textContent = (u.display || u.username || '—') + ' · ' + role;
    $('#whoBox').title = '当前登录：' + (u.username || '') + '（' + role + '）';
    $('#navUser').textContent = isAdmin() ? '👥 用户管理' : '👤 我的账号';
    $('#userAdminBox').style.display = isAdmin() ? '' : 'none';
    const hour = new Date().getHours();
    const hi = hour < 6 ? '夜深了，早点睡 🌙' : hour < 11 ? '早上好呀 🌤'
        : hour < 14 ? '中午好 🍚' : hour < 18 ? '下午好 ☀️' : '晚上好 🌆';
    $('#userHi').textContent = (ME ? (ME.display || ME.username) : '你') + '，' + hi;
    $('#userSub').textContent = isAdmin()
        ? '你是管理员：可以新增成员、调整角色、停用账号和重置密码'
        : '你是普通用户：可以改资料和密码，成员管理由管理员负责';
}

function statCard(label, value, sub) {
    return `<div class="stat"><div class="k">${esc(label)}</div>
        <div class="v">${value}</div>
        <div class="s">${esc(sub || '')}</div></div>`;
}

function renderUser() {
    const u = ME || {};
    $('#pfUsername').value = u.username || '';
    $('#pfRole').value = u.roleText || ROLE_TEXT[u.role] || '';
    $('#pfDisplay').value = u.display || '';
    $('#pfNote').value = u.note || '';

    const cards = [
        statCard('我的角色', esc(u.roleText || '普通用户'), isAdmin() ? '可以管理全部成员' : '仅管理自己的账号'),
        statCard('注册时间', esc(u.created || '—'), '账号创建日期'),
        statCard('上次登录', esc(u.lastLogin || '—'), '最近一次成功登录'),
        statCard('会话状态', '已登录', '密码用加盐哈希存储')
    ];
    $('#userStats').innerHTML = cards.join('');

    if (isAdmin()) loadUsers();
}

async function loadUsers() {
    try {
        const d = await api('user');
        USERS = d.rows || [];
        $('#userCount').textContent =
            `共 ${d.count} 人 · 管理员 ${d.admin} 人 · 启用 ${d.active} 人`;
        $('#userTable tbody').innerHTML = USERS.map(u => {
            const self = ME && u.id === ME.id;
            return `<tr>
                <td>${esc(u.username)}${self ? ' <span class="tag tag-me">我</span>' : ''}</td>
                <td>${esc(u.display)}</td>
                <td><span class="tag ${u.role === 'admin' ? 'tag-admin' : 'tag-user'}">${esc(u.roleText)}</span></td>
                <td><span class="tag ${u.status === 1 ? 'tag-on' : 'tag-off'}">${u.status === 1 ? '启用' : '停用'}</span></td>
                <td class="muted">${esc(u.lastLogin || '—')}</td>
                <td class="row-act">
                    <button class="btn ghost xs" data-act="edit" data-id="${u.id}">编辑</button>
                    <button class="btn ghost xs" data-act="pwd" data-id="${u.id}">重置密码</button>
                    <button class="btn ghost xs danger" data-act="del" data-id="${u.id}" ${self ? 'disabled' : ''}>删除</button>
                </td>
            </tr>`;
        }).join('') || '<tr><td colspan="6" class="muted">还没有成员</td></tr>';
    } catch (e) { toast(e.message); }
}

function findUser(id) {
    return USERS.find(u => String(u.id) === String(id));
}

let USER_BOUND = false;
function bindUserEvents() {
    if (USER_BOUND) return;
    USER_BOUND = true;

    $('#btnLogout').addEventListener('click', async () => {
        if (!confirm('确定退出登录吗？')) return;
        try { await api('auth/logout', {method: 'POST'}); } catch (e) {}
        location.href = 'login';
    });

    // 保存个人资料
    $('#pfForm').addEventListener('submit', async e => {
        e.preventDefault();
        const display = $('#pfDisplay').value.trim();
        if (!display) { toast('显示名不能为空'); return; }
        try {
            const r = await api('auth/profile', {method: 'POST',
                body: {display, note: $('#pfNote').value.trim()}});
            ME = r.user;
            paintWho();
            renderUser();
            toast('资料已保存');
        } catch (err) { toast(err.message); }
    });

    // 修改密码
    $('#pwdForm').addEventListener('submit', async e => {
        e.preventDefault();
        const old = $('#pwdOld').value, nw = $('#pwdNew').value, nw2 = $('#pwdNew2').value;
        if (!old) { toast('请先填原密码'); return; }
        if (nw.length < 6) { toast('新密码至少 6 位'); return; }
        if (nw !== nw2) { toast('两次输入的新密码不一样'); return; }
        try {
            await api('auth/password', {method: 'POST', body: {old, new: nw}});
            $('#pwdOld').value = $('#pwdNew').value = $('#pwdNew2').value = '';
            toast('密码已更新，下次用新密码登录');
        } catch (err) { toast(err.message); }
    });

    // 新增成员
    $('#newUserForm').addEventListener('submit', async e => {
        e.preventDefault();
        const username = $('#nuName').value.trim();
        const password = $('#nuPwd').value.trim();
        if (!username) { toast('用户名不能为空'); return; }
        if (password.length < 6) { toast('初始密码至少 6 位'); return; }
        try {
            await api('user', {method: 'POST', body: {
                username, password, display: $('#nuDisplay').value.trim(),
                role: $('#nuRole').value, note: $('#nuNote').value.trim()}});
            $('#newUserForm').reset();
            loadUsers();
            toast('成员已添加：' + username);
        } catch (err) { toast(err.message); }
    });

    // 成员列表操作
    $('#userTable').addEventListener('click', async e => {
        const btn = e.target.closest('button[data-act]');
        if (!btn) return;
        const u = findUser(btn.dataset.id);
        if (!u) return;
        if (btn.dataset.act === 'edit') {
            $('#mId').value = u.id;
            $('#mUsername').value = u.username;
            $('#mDisplay').value = u.display;
            $('#mRole').value = u.role;
            $('#mStatus').value = String(u.status);
            $('#mNote').value = u.note || '';
            $('#memberDialog').showModal();
        }
        if (btn.dataset.act === 'pwd') {
            $('#mpId').value = u.id;
            $('#mpName').value = u.username + '（' + u.display + '）';
            $('#mpPwd').value = '';
            $('#memberPwdDialog').showModal();
        }
        if (btn.dataset.act === 'del') {
            if (!confirm('删除成员「' + u.username + '」？此操作不可恢复。')) return;
            try {
                await api('user?id=' + u.id, {method: 'DELETE'});
                loadUsers();
                toast('已删除');
            } catch (err) { toast(err.message); }
        }
    });

    // 编辑成员
    $('#memberForm').addEventListener('submit', async e => {
        e.preventDefault();
        try {
            await api('user', {method: 'PUT', body: {
                id: Number($('#mId').value),
                display: $('#mDisplay').value.trim(),
                role: $('#mRole').value,
                status: $('#mStatus').value,
                note: $('#mNote').value.trim()}});
            $('#memberDialog').close();
            loadUsers();
            toast('成员信息已更新');
        } catch (err) { toast(err.message); }
    });
    $('#btnMemberCancel').addEventListener('click', () => $('#memberDialog').close());

    // 重置成员密码
    $('#memberPwdForm').addEventListener('submit', async e => {
        e.preventDefault();
        const pwd = $('#mpPwd').value.trim();
        if (pwd.length < 6) { toast('新密码至少 6 位'); return; }
        try {
            await api('user/pwd', {method: 'POST',
                body: {id: Number($('#mpId').value), password: pwd}});
            $('#memberPwdDialog').close();
            toast('密码已重置');
        } catch (err) { toast(err.message); }
    });
    $('#btnMemberPwdCancel').addEventListener('click', () => $('#memberPwdDialog').close());
}

