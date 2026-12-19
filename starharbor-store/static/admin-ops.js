(() => {
  'use strict';
  const A = window.StarharborAdmin; if (!A) return;
  const {api, shell, table, toast, actionButton, money} = A;
  const $ = (s, r = document) => r.querySelector(s);
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined && text !== null) n.textContent = text; return n; };
  const tag = (text, kind = '') => el('span', 'tag ' + kind, text);
  const when = v => v ? String(v).slice(0, 16).replace('T', ' ') : '—';
  const bytes = n => n >= 1073741824 ? (n / 1073741824).toFixed(2) + ' GB' : n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? (n / 1024).toFixed(1) + ' KB' : n + ' B';
  const json = (method, body) => ({method, body: JSON.stringify(body || {})});
  const modal = node => { $('#modalBody').replaceChildren(node); $('#modal').showModal(); };
  const closeModal = () => $('#modal').close();
  function field(form, label, name, {type = 'text', value = '', placeholder = '', required = false, hint = '', options = null} = {}) {
    const l = el('label', '', label); let input;
    if (options) { input = el('select'); options.forEach(([v, t]) => { const o = el('option', '', t); o.value = v; input.append(o); }); }
    else if (type === 'textarea') { input = el('textarea'); input.rows = 3; }
    else { input = el('input'); input.type = type; }
    input.name = name; input.value = value ?? ''; input.placeholder = placeholder; input.required = required; if (type === 'password') input.autocomplete = 'new-password';
    l.append(input); if (hint) l.append(el('span', 'field-hint', hint)); form.append(l); return input;
  }
  function confirmTwice(message) { return window.confirm(message) && window.confirm('请再次确认：' + message); }
  function credentialsBox(creds, note) {
    const box = el('div', 'key-once'); box.textContent = Object.entries(creds).map(([k, v]) => `${k}: ${v}`).join('\n') + '\n\n' + (note || '凭据只显示这一次，请立即保存到对接方后台。');
    return box;
  }

  /* ================= 上游站点 ================= */
  async function upstream() {
    const content = shell('上游站点与采购', 'SUPPLY · UPSTREAM');
    const add = actionButton('新增上游站点', () => siteForm(), 'button mint');
    const fill = actionButton('补全图片', async () => { try { const r = await api('/api/admin/upstream/fill-images', json('POST', {})); toast(`已补全 ${r.filled} 张图片` + (r.failed ? `，${r.failed} 张下载失败` : '') + (r.remaining ? `，还有 ${r.remaining} 张待处理（可再点一次）` : '') + (r.no_picture ? `；${r.no_picture} 个商品上游本身无图` : '') + (r.errors && r.errors.length ? '；' + r.errors.join('；') : '')); } catch (e) { toast(e.message); } });
    const fillDesc = actionButton('同步描述', async () => { try { const r = await api('/api/admin/upstream/fill-descriptions', json('POST', {})); toast(`已更新 ${r.updated} 个商品描述` + (r.skipped_edited ? `，${r.skipped_edited} 个已被手动修改（不覆盖）` : '') + (r.empty ? `，${r.empty} 个上游本身无描述` : '') + (r.incomplete ? `，${r.incomplete} 个未完成（可再点一次）` : '') + (r.errors && r.errors.length ? '；' + r.errors.join('；') : '')); } catch (e) { toast(e.message); } });
    $('.content-head', content).append(fillDesc, fill, add);
    const [sites, jobs] = await Promise.all([api('/api/admin/upstream/sites'), api('/api/admin/upstream/jobs')]);
    const protocols = sites.protocols || [];
    const failed = jobs.counts?.failed || 0, waiting = jobs.counts?.waiting || 0;
    if (failed) content.append(el('p', 'notice bad', `有 ${failed} 个采购任务待人工处理：上游下单失败或结果不确定。系统不会自动重试，请先到上游后台核对是否已成交，再选择「重试」或「人工交付」。`));
    content.append(el('p', 'notice', '支持协议：星屿 STARHARBOR、异次元 acg-faka（店铺共享）、萌次元 mcy-shop（OpenApi 插件）、独角数卡 Dujiao-Next。导入的商品在前台显示为「自动发卡」（不显示货源标识），买家付款后自动向上游下单取卡并交付；商品图片与描述（含描述中的图片）会一并导入到本站；同步时，未被手动修改过的描述会跟随上游更新。'));

    const sitePanel = el('section', 'panel'); const head = el('div', 'panel-head'); head.append(el('h2', '', `上游站点（${(sites.items || []).length}）`)); sitePanel.append(head);
    if (!(sites.items || []).length) sitePanel.append(el('p', 'field-hint', '还没有上游站点。点击右上角「新增上游站点」，填写对方网站地址与对接凭据。'));
    else {
      const wrap = el('div', 'table-wrap');
      wrap.append(table(['名称', '协议', 'API 地址', '加价', '导入商品', '同步', '状态', '操作'], sites.items.map(s => [
        s.name, s.protocol_name, s.base_url, s.markup_type === 'percent' ? `+${(s.markup_value / 100).toFixed(2)}%` : `+${money(s.markup_value)}`, s.products,
        `每 ${s.sync_minutes} 分钟 · ${when(s.last_sync_at)}`, s.last_error ? tag('同步异常', 'bad') : (s.active ? tag('启用') : tag('停用', 'muted')),
        (() => { const w = el('div', 'actions'); w.append(
          actionButton('测试', async () => { try { const r = await api(`/api/admin/upstream/sites/${s.id}/test`, json('POST')); toast(`连接成功：${r.result.name || ''} 余额 ${r.result.balance ?? (r.result.balance_cents != null ? money(r.result.balance_cents) : '—')}`); } catch (e) { toast(e.message); } }),
          actionButton('选品导入', () => remoteProducts(s)),
          actionButton('立即同步', async () => { try { const r = await api(`/api/admin/upstream/sites/${s.id}/sync`, json('POST')); toast(`已同步 ${r.updated} 个商品`); upstream(); } catch (e) { toast(e.message); } }),
          actionButton('编辑', () => siteForm(s, protocols))); return w; })()
      ])));
      sitePanel.append(wrap);
      sites.items.filter(s => s.last_error).forEach(s => sitePanel.append(el('p', 'notice warn', `${s.name}：${s.last_error}`)));
    }
    content.append(sitePanel);

    const jobPanel = el('section', 'panel'); const jh = el('div', 'panel-head'); jh.append(el('h2', '', '采购任务'));
    const filter = el('select'); [['', '全部'], ['failed', `待处理 (${failed})`], ['waiting', `等待上游发货 (${waiting})`], ['done', '已完成'], ['processing', '处理中']].forEach(([v, t]) => { const o = el('option', '', t); o.value = v; filter.append(o); });
    jh.append(filter); jobPanel.append(jh); const list = el('div'); jobPanel.append(list); content.append(jobPanel);
    const statusTag = s => ({failed: tag('待处理', 'bad'), waiting: tag('等待上游', 'info'), done: tag('完成'), pending: tag('排队', 'warn'), processing: tag('处理中', 'warn')}[s] || tag(s, 'muted'));
    async function loadJobs() {
      const data = filter.value ? await api('/api/admin/upstream/jobs?status=' + filter.value) : jobs;
      list.replaceChildren();
      if (!(data.items || []).length) { list.append(el('p', 'field-hint', '暂无采购任务。')); return; }
      const wrap = el('div', 'table-wrap');
      wrap.append(table(['订单号', '商品', '上游', '数量', '状态', '上游单号', '说明', '尝试', '操作'], data.items.map(j => [
        j.order_no, j.product_name, j.site_name, j.quantity, statusTag(j.status), j.remote_order_no || '—', [j.note, j.last_error].filter(Boolean).join('：') || '—', j.attempts,
        (() => { const w = el('div', 'actions');
          if (['failed', 'waiting'].includes(j.status)) w.append(actionButton(j.status === 'waiting' ? '查询上游' : '重试', async () => {
            const msg = j.protocol === 'mcy' ? '萌次元上游的 trade_no 去重未经核实：请先确认上游没有这笔订单再重试，否则可能重复采购。确定重试？' : '确认已在上游核对过原订单，使用同一幂等号重试？';
            if (!window.confirm(msg)) return;
            try { const r = await api(`/api/admin/upstream/jobs/${j.id}/retry`, json('POST', {confirmed: true})); toast(r.job.status === 'done' ? '已从上游取到卡密并交付' : `结果：${r.job.status}`); upstream(); } catch (e) { toast(e.message); } }));
          if (j.status !== 'done') w.append(actionButton('人工交付', () => resolveJob(j)));
          return w; })()
      ])));
      list.append(wrap);
    }
    filter.onchange = () => loadJobs().catch(e => toast(e.message));
    await loadJobs();
  }
  function resolveJob(job) {
    const form = el('form', 'form'); form.append(el('h2', '', '人工交付 / 标记已处理'), el('p', 'notice warn', `订单 ${job.order_no} · ${job.product_name}。填写交付内容会立即发给买家；留空则只标记任务已处理（例如已在订单页手工发货）。`));
    const content = field(form, '交付内容（可选）', 'content', {type: 'textarea'});
    const b = el('button', 'button', '确认'); form.append(b);
    form.onsubmit = async e => { e.preventDefault(); if (!window.confirm('确认人工处理此采购任务？')) return; try { await api(`/api/admin/upstream/jobs/${job.id}/resolve`, json('POST', {confirmed: true, content: content.value})); closeModal(); toast('已处理'); upstream(); } catch (err) { toast(err.message); } };
    modal(form);
  }
  async function siteForm(site = null, protocols = null) {
    protocols = protocols || (await api('/api/admin/upstream/sites')).protocols;
    const form = el('form', 'form'); form.append(el('h2', '', site ? `编辑上游 · ${site.name}` : '新增上游站点'));
    const name = field(form, '名称', 'name', {value: site?.name, required: true, placeholder: '如 主货源A'});
    const protocol = field(form, '对接协议', 'protocol', {options: protocols.map(p => [p.id, p.name]), value: site?.protocol || 'acgfaka'});
    const base = field(form, '网站根地址', 'base_url', {value: site?.base_url, required: true, placeholder: 'https://supplier.example.com', hint: '只填根地址；只允许公网 http/https，禁止内网地址。'});
    const row = el('div', 'form-row'); form.append(row);
    const cid = field(row, '凭据 ID', 'cred_id', {required: !site, placeholder: site ? `已保存（${site.cred_id_hint}），留空不改` : ''});
    const sec = field(row, '凭据密钥', 'cred_secret', {type: 'password', required: !site, placeholder: site ? '已加密保存，留空不改' : ''});
    const relabel = () => { const p = protocols.find(x => x.id === protocol.value); if (p) { cid.parentElement.firstChild.textContent = p.cred_labels[0]; sec.parentElement.firstChild.textContent = p.cred_labels[1]; } };
    protocol.onchange = relabel; relabel();
    const row2 = el('div', 'form-row'); form.append(row2);
    const mtype = field(row2, '默认加价方式', 'markup_type', {options: [['percent', '百分比'], ['fixed', '固定金额']], value: site?.markup_type || 'percent'});
    const mval = field(row2, '加价值', 'markup_value', {type: 'number', value: site ? (site.markup_type === 'percent' ? site.markup_value / 100 : site.markup_value / 100) : 10, hint: '百分比填 10 表示 +10%；固定金额填元，如 1.5'});
    const sync = field(form, '自动同步间隔（分钟）', 'sync_minutes', {type: 'number', value: site?.sync_minutes || 30, hint: '同步价格与库存，最短 5 分钟。'});
    let active = null; if (site) { const l = el('label', 'check'); active = el('input'); active.type = 'checkbox'; active.checked = site.active; l.append(active, el('span', '', '启用此上游')); form.append(l); }
    const b = el('button', 'button', '保存'); form.append(b);
    form.onsubmit = async e => {
      e.preventDefault();
      const v = Number(mval.value || 0); const payload = {name: name.value, protocol: protocol.value, base_url: base.value.trim(), markup_type: mtype.value, markup_value: Math.round(v * 100), sync_minutes: Number(sync.value || 30)};
      if (cid.value) payload.cred_id = cid.value.trim(); if (sec.value) payload.cred_secret = sec.value.trim(); if (active) payload.active = active.checked;
      try { await api(site ? `/api/admin/upstream/sites/${site.id}` : '/api/admin/upstream/sites', json(site ? 'PUT' : 'POST', payload)); closeModal(); toast('上游站点已保存'); upstream(); } catch (err) { toast(err.message); }
    };
    modal(form);
  }
  async function remoteProducts(site) {
    const box = el('div', 'form'); box.append(el('h2', '', `选品导入 · ${site.name}`), el('p', 'field-hint', '正在拉取上游商品…')); modal(box);
    try {
      const [{items}, cats] = await Promise.all([api(`/api/admin/upstream/sites/${site.id}/remote-products`), api('/api/admin/categories')]);
      box.replaceChildren(el('h2', '', `选品导入 · ${site.name}`));
      const row = el('div', 'form-row'); box.append(row);
      const mtype = field(row, '加价方式', 'mt', {options: [['percent', '百分比'], ['fixed', '固定金额']], value: site.markup_type});
      const mval = field(row, '加价值', 'mv', {type: 'number', value: (site.markup_value / 100)});
      const cat = field(box, '导入到分类', 'cat', {options: [['', '不分类'], ...(cats.items || []).map(c => [String(c.id), c.name])]});
      const list = el('div', 'table-wrap'); const checks = [];
      list.append(table(['', '上游商品', '拿货价', '库存', '本地售价(默认加价)', '状态'], items.map(it => { const c = el('input'); c.type = 'checkbox'; c.value = it.id; c.disabled = !!it.imported_product_id || it.cost_cents == null; checks.push(c); return [c, it.name, it.cost_cents == null ? '未知' : money(it.cost_cents), it.stock == null ? '未知' : it.stock, it.suggested_price_cents == null ? '—' : money(it.suggested_price_cents), it.imported_product_id ? tag('已导入', 'info') : tag('可导入', 'muted')]; })));
      box.append(list);
      const go = el('button', 'button', '导入所选'); box.append(go);
      go.onclick = async () => {
        const ids = checks.filter(c => c.checked).map(c => c.value); if (!ids.length) return toast('请先勾选商品');
        try { const r = await api(`/api/admin/upstream/sites/${site.id}/import`, json('POST', {remote_ids: ids, markup_type: mtype.value, markup_value: Math.round(Number(mval.value || 0) * 100), category_id: cat.value ? Number(cat.value) : null})); closeModal(); toast(`已导入 ${r.imported} 个商品`); upstream(); } catch (e) { toast(e.message); }
      };
    } catch (e) { box.append(el('p', 'notice bad', e.message)); }
  }

  /* ================= 对接商户（下游） ================= */
  async function resellers() {
    const content = shell('对接商户（下游分销）', 'SUPPLY · DOWNSTREAM');
    const data = await api('/api/admin/resellers'); const protocols = data.protocols || [];
    $('.content-head', content).append(actionButton('新增对接商户', () => resellerForm(protocols), 'button mint'));
    content.append(el('p', 'notice', '对接商户用预存款从本站进货：按对接价扣余额、即时发卡；余额不足会拒单。可选协议：星屿原生 HMAC API、异次元店铺共享兼容、萌次元 OpenApi 兼容、独角数卡 Dujiao-Next 兼容。对方填写的「网站地址」就是本站根地址。'));
    const panel = el('section', 'panel'); panel.append(el('h2', '', `对接商户（${(data.items || []).length}）`));
    if (!(data.items || []).length) panel.append(el('p', 'field-hint', '还没有对接商户。'));
    else {
      const wrap = el('div', 'table-wrap');
      wrap.append(table(['名称', '协议', '凭据', '对接价', '余额', 'IP 白名单', '状态', '操作'], data.items.map(r => [
        r.name, r.protocol_name, r.app_id ? `app_id ${r.app_id}` : `${r.prefix}…`, r.discount_bp === 10000 ? '零售价' : `零售价 × ${(r.discount_bp / 100).toFixed(2)}%`, money(r.balance_cents),
        r.ip_whitelist || '不限', r.active ? tag('启用') : tag('停用', 'muted'),
        (() => { const w = el('div', 'actions'); w.append(actionButton('定价/可见', () => resellerDetail(r.id)), actionButton('调余额', () => balanceForm(r)), actionButton('设置', () => resellerForm(protocols, r)),
          actionButton('重置密钥', async () => { if (!confirmTwice(`重置「${r.name}」的对接密钥？旧密钥立即失效。`)) return; try { const x = await api(`/api/admin/resellers/${r.id}/rotate`, json('POST', {confirmed: true})); const box = el('div'); box.append(el('h2', '', '新凭据'), credentialsBox(x.credentials)); modal(box); } catch (e) { toast(e.message); } })); return w; })()
      ])));
      panel.append(wrap);
    }
    content.append(panel);
    const doc = el('section', 'panel'); doc.append(el('h2', '', '对方如何填写'));
    const dl = el('dl', 'kv'); [['星屿 / 自研', '/api/v1/products · /api/v1/orders（HMAC：X-Api-Key + 时间窗 + nonce）'], ['异次元 acg-faka', '店铺共享：网站地址填本站根地址，商户ID=app_id，密钥=app_key'], ['萌次元 mcy-shop', 'OpenApi：/plugin/open-api/*，Api-Id=app_id，签名密钥=app_key'], ['独角数卡 Dujiao-Next', '上游 API：/api/v1/upstream/*，Api Key / Api Secret']].forEach(([k, v]) => dl.append(el('dt', '', k), el('dd', 'mono', v)));
    doc.append(dl, el('p', 'field-hint', '完整签名说明与示例见 docs/API.md「上下游对接」。')); content.append(doc);
  }
  function resellerForm(protocols, r = null) {
    const form = el('form', 'form'); form.append(el('h2', '', r ? `设置 · ${r.name}` : '新增对接商户'));
    const name = r ? null : field(form, '名称', 'name', {required: true, placeholder: '如 下游站点 A'});
    const protocol = r ? null : field(form, '对接协议', 'protocol', {options: protocols.map(p => [p.id, p.name]), hint: '对方使用的系统；创建后不可更改。'});
    const disc = field(form, '统一对接价（零售价的百分比）', 'd', {type: 'number', value: r ? r.discount_bp / 100 : 90, hint: '90 表示按零售价 9 折供货；单个商品可在「定价/可见」里单独设价。'});
    const allL = el('label', 'check'); const all = el('input'); all.type = 'checkbox'; all.checked = r ? r.all_products : true; allL.append(all, el('span', '', '默认开放全部在售商品（取消后只开放单独勾选的商品）')); form.append(allL);
    const ips = field(form, 'IP 白名单（可选）', 'ip', {type: 'textarea', value: r?.ip_whitelist?.replace(/,/g, '\n') || '', hint: '每行一个 IP 或网段（如 203.0.113.7 或 203.0.113.0/24）；留空不限制。'});
    let active = null; if (r) { const l = el('label', 'check'); active = el('input'); active.type = 'checkbox'; active.checked = r.active; l.append(active, el('span', '', '启用')); form.append(l); }
    const b = el('button', 'button', r ? '保存' : '创建并生成凭据'); form.append(b);
    form.onsubmit = async e => {
      e.preventDefault(); const payload = {discount_bp: Math.round(Number(disc.value || 100) * 100), all_products: all.checked, ip_whitelist: ips.value};
      try {
        if (r) { if (active) payload.active = active.checked; await api(`/api/admin/resellers/${r.id}`, json('PUT', payload)); closeModal(); toast('已保存'); resellers(); }
        else { Object.assign(payload, {name: name.value, protocol: protocol.value}); const x = await api('/api/admin/resellers', json('POST', payload)); const box = el('div'); box.append(el('h2', '', '对接凭据'), credentialsBox(x.credentials), el('p', 'field-hint', '记得先「调余额」为对方预存款，余额不足时下单会被拒绝。')); modal(box); resellers(); }
      } catch (err) { toast(err.message); }
    };
    modal(form);
  }
  function balanceForm(r) {
    const form = el('form', 'form'); form.append(el('h2', '', `调整预存款 · ${r.name}`), el('p', 'field-hint', `当前余额 ${money(r.balance_cents)}。正数为充值，负数为扣减；对方也可通过 /api/v1/balance/topup 用在线支付渠道自助充值。`));
    const amt = field(form, '金额（元）', 'a', {type: 'number', required: true, placeholder: '如 100 或 -20'}); const note = field(form, '备注', 'n');
    const b = el('button', 'button', '确认调整'); form.append(b);
    form.onsubmit = async e => { e.preventDefault(); const cents = Math.round(Number(amt.value) * 100); if (!cents) return toast('金额不能为 0'); if (!window.confirm(`确认${cents > 0 ? '增加' : '扣减'} ${money(Math.abs(cents))}？`)) return;
      try { await api(`/api/admin/resellers/${r.id}/balance`, json('POST', {amount_cents: cents, note: note.value, confirmed: true})); closeModal(); toast('余额已调整'); resellers(); } catch (err) { toast(err.message); } };
    modal(form);
  }
  async function resellerDetail(id) {
    const data = await api(`/api/admin/resellers/${id}`); const r = data.reseller;
    const box = el('div', 'form'); box.append(el('h2', '', `对接价与可见商品 · ${r.name}`), el('p', 'field-hint', '单独价格留空 = 按统一对接价；取消勾选 = 对该商户隐藏。'));
    const rows = data.products.map(p => { const v = el('input'); v.type = 'checkbox'; v.checked = p.visible; const price = el('input'); price.type = 'number'; price.step = '0.01'; price.min = '0'; price.placeholder = (p.supply_price_cents / 100).toFixed(2); price.value = p.override_cents == null ? '' : (p.override_cents / 100).toFixed(2); price.style.width = '110px'; return {p, v, price}; });
    const wrap = el('div', 'table-wrap'); wrap.append(table(['开放', '商品', '零售价', '库存', '对接价（元）'], rows.map(x => [x.v, x.p.name, money(x.p.retail_price_cents), x.p.stock, x.price]))); box.append(wrap);
    const save = el('button', 'button', '保存定价'); box.append(save);
    save.onclick = async () => { try { await api(`/api/admin/resellers/${id}`, json('PUT', {prices: rows.map(x => ({product_id: x.p.id, visible: x.v.checked, price_cents: x.price.value === '' ? null : Math.round(Number(x.price.value) * 100)}))})); closeModal(); toast('定价已保存'); resellers(); } catch (e) { toast(e.message); } };
    modal(box);
  }

  /* ================= 系统管理 / 搬家 ================= */
  async function system() {
    const content = shell('系统管理 / 搬家', 'SYSTEM · MIGRATION');
    let ov, bk, dom;
    try { [ov, bk, dom] = await Promise.all([api('/api/admin/system/overview'), api('/api/admin/system/backups'), api('/api/admin/system/domain')]); }
    catch (e) { content.append(el('p', 'notice bad', e.message)); return; }
    const stats = el('div', 'stats');
    [['当前版本', ov.version], ['数据库大小', bytes(ov.database.total_bytes)], ['备份占用', bytes(ov.disk.backups_bytes)], ['磁盘剩余', bytes(ov.disk.free)]].forEach(([k, v]) => { const s = el('div', 'stat'); s.append(el('small', '', k), el('strong', '', v)); stats.append(s); });
    content.append(stats);
    const health = el('section', 'panel'); health.append(el('h2', '', '健康检查')); const hg = el('div', 'health');
    ov.health.forEach(h => { const d = el('div'); const t = el('div'); t.append(el('b', '', h.name), el('small', '', h.detail)); d.append(el('span', 'dot' + (h.ok ? '' : ' bad')), t); hg.append(d); }); health.append(hg); content.append(health);

    // backups
    const bp = el('section', 'panel'); const bh = el('div', 'panel-head'); bh.append(el('h2', '', '一键备份'));
    const make = actionButton('立即备份', () => backupForm(), 'button'); bh.append(make); bp.append(bh);
    bp.append(el('p', 'field-hint', '备份包含数据库一致性快照（含后台加密保存的支付/通知/上游配置）与上传文件，存放在数据卷 backups/ 目录，不对外公开；下载需要管理员登录并使用 5 分钟一次性链接。'));
    const bwrap = el('div', 'table-wrap');
    bwrap.append(table(['文件', '大小', '时间', '加密', '操作'], (bk.items || []).map(b => [el('span', 'mono', b.name), bytes(b.size), when(b.created_at), b.encrypted ? tag('密码保护', 'info') : tag('未加密', 'muted'),
      (() => { const w = el('div', 'actions'); w.append(actionButton('下载', async () => { if (!window.confirm('生成一次性下载链接并下载此备份？')) return; try { const r = await api(`/api/admin/system/backups/${b.name}/token`, json('POST', {confirmed: true})); location.assign(r.url); } catch (e) { toast(e.message); } }),
        actionButton('删除', async () => { if (!confirmTwice(`删除备份 ${b.name}？此操作不可恢复。`)) return; try { await api(`/api/admin/system/backups/${b.name}`, json('DELETE', {confirmed: true})); toast('已删除'); system(); } catch (e) { toast(e.message); } }, 'ghost danger')); return w; })()])));
    if (!(bk.items || []).length) bp.append(el('p', 'notice warn', '还没有任何备份，建议立即备份一次。')); else bp.append(bwrap);
    const sched = el('form', 'filters'); sched.style.marginTop = '14px';
    const hours = field(sched, '自动备份间隔（小时，0=关闭）', 'h', {type: 'number', value: bk.schedule.interval_hours}); const keep = field(sched, '保留份数', 'k', {type: 'number', value: bk.schedule.keep});
    const sb = el('button', 'button', '保存计划'); sched.append(sb); bp.append(sched);
    sched.onsubmit = async e => { e.preventDefault(); if (!window.confirm('保存自动备份计划？')) return; try { await api('/api/admin/system/backups/schedule', json('PUT', {confirmed: true, interval_hours: Number(hours.value), keep: Number(keep.value)})); toast('自动备份计划已保存'); } catch (err) { toast(err.message); } };
    content.append(bp);

    // restore
    const rp = el('section', 'panel'); rp.append(el('h2', '', '一键恢复'));
    rp.append(el('p', 'notice warn', '恢复会覆盖当前全部数据。系统会先自动备份当前数据，再校验备份格式、版本与 sha256 完整性；完成后需要重新登录。新服务器必须沿用原来的 APP_SECRET_KEY 与 ADMIN_EMAIL。'));
    const rf = el('form', 'form'); const file = el('input'); file.type = 'file'; file.accept = '.zip,.shbk'; file.required = true; const fl = el('label', '', '备份文件（.zip / .shbk）'); fl.append(file); rf.append(fl);
    const pw = field(rf, '备份密码（加密备份才需要）', 'pw', {type: 'password'}); const ct = field(rf, '输入“恢复备份”以确认', 'ct', {required: true, placeholder: '恢复备份'});
    const prog = el('div', 'progress'); const bar = el('i'); prog.append(bar); prog.hidden = true; rf.append(prog);
    const rb = el('button', 'button danger', '上传并恢复'); rf.append(rb); rp.append(rf); content.append(rp);
    rf.onsubmit = async e => {
      e.preventDefault(); const f = file.files[0]; if (!f) return; if (!confirmTwice('用该备份覆盖当前全部数据？')) return;
      rb.disabled = true; prog.hidden = false;
      try {
        const buf = await f.arrayBuffer(); const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', buf))).map(x => x.toString(16).padStart(2, '0')).join('');
        const init = await api('/api/admin/system/restore/init', json('POST', {size: buf.byteLength, sha256: digest}));
        let offset = 0; const size = init.chunk_size;
        while (offset < buf.byteLength) {
          const chunk = buf.slice(offset, offset + size);
          const res = await fetch(`/api/admin/system/restore/${init.upload_id}/chunk?offset=${offset}`, {method: 'PUT', credentials: 'same-origin', headers: {'Content-Type': 'application/octet-stream', 'X-CSRF-Token': A.state.csrf}, body: chunk});
          const d = await res.json(); if (!res.ok || d.ok === false) throw Error(d.error || '上传失败');
          offset = d.received; bar.style.width = Math.round(offset / buf.byteLength * 100) + '%';
        }
        const r = await api(`/api/admin/system/restore/${init.upload_id}/finish`, json('POST', {confirmed: true, confirm_text: ct.value, password: pw.value}));
        window.alert(`恢复完成（备份时间 ${when(r.backup_created_at)}）。恢复前的数据已自动备份为 ${r.safety_backup}。${r.warning ? '\n注意：' + r.warning : ''}\n请重新登录。`);
        location.reload();
      } catch (err) { toast(err.message); rb.disabled = false; }
    };

    // domain
    const dp = el('section', 'panel'); dp.append(el('h2', '', '换域名'));
    const kv = el('dl', 'kv'); [['当前公开地址', dom.current], ['后台覆盖值', dom.override || '未设置（使用 .env）'], ['.env 中的值', dom.env_value || '—']].forEach(([k, v]) => kv.append(el('dt', '', k), el('dd', 'mono', v))); dp.append(kv);
    const df = el('form', 'filters'); df.style.marginTop = '14px'; const url = field(df, '新的站点地址', 'u', {placeholder: 'https://shop.example.com', required: true}); const check = el('button', 'button', '连通性自检'); df.append(check); dp.append(df);
    const result = el('div'); dp.append(result);
    const renderChecklist = list => { const w = el('div', 'table-wrap'); w.append(table(['需要更新的位置', '地址', '启用', '操作说明'], list.map(r => [r.item, el('span', 'mono', r.url || '—'), r.enabled ? tag('是') : tag('否', 'muted'), r.action]))); return w; };
    dp.append(el('h3', '', '换域名后需要通知/修改的地方'), renderChecklist(dom.checklist));
    df.onsubmit = async e => {
      e.preventDefault(); result.replaceChildren(el('p', 'field-hint', '正在检查…'));
      try {
        const r = await api('/api/admin/system/domain/check', json('POST', {url: url.value.trim()}));
        result.replaceChildren(el('p', 'notice ' + (r.check.ok ? 'ok' : 'warn'), (r.check.ok ? '自检通过：' : '自检未通过：') + r.check.detail), renderChecklist(r.checklist));
        const force = el('label', 'check'); const fc = el('input'); fc.type = 'checkbox'; force.append(fc, el('span', '', '自检未通过也强制保存（DNS/证书尚未生效时）')); if (!r.check.ok) result.append(force);
        const save = actionButton('保存为站点地址', async () => { if (!confirmTwice(`把站点公开地址改为 ${r.url}？sitemap、canonical 与支付回调地址将立即使用新地址。`)) return; try { await api('/api/admin/system/domain', json('PUT', {confirmed: true, url: r.url, force: fc.checked})); toast('站点地址已更新'); system(); } catch (err) { toast(err.message); } }, 'button mint');
        result.append(save);
      } catch (err) { result.replaceChildren(el('p', 'notice bad', err.message)); }
    };
    if (dom.override) dp.append(actionButton('恢复使用 .env 中的地址', async () => { if (!window.confirm('删除后台覆盖值？')) return; try { await api('/api/admin/system/domain', json('PUT', {confirmed: true, reset: true})); system(); } catch (e) { toast(e.message); } }));
    content.append(dp);

    // migration wizard
    const mp = el('section', 'panel'); mp.append(el('h2', '', '迁移向导'));
    const split = el('div', 'split'); const left = el('div'); const right = el('div');
    left.append(el('h3', '', '新服务器一键安装'), el('pre', 'cmd', ov.install_commands.join('\n')));
    const ol = el('ol', 'steps'); ov.import_steps.forEach(s => ol.append(el('li', '', s))); right.append(el('h3', '', '导入备份步骤'), ol, el('p', 'field-hint', `根密钥指纹：${ov.secret_fingerprint}（新服务器应一致）`));
    split.append(left, right); mp.append(split);
    mp.append(el('h3', '', '数据表'));
    const tw = el('div', 'table-wrap'); tw.append(table(['表', '行数'], ov.tables.map(t => [el('span', 'mono', t.name), t.rows]))); mp.append(tw);
    content.append(mp);
  }
  function backupForm() {
    const form = el('form', 'form'); form.append(el('h2', '', '立即备份'));
    const pw = field(form, '备份密码（可选，8 位以上）', 'pw', {type: 'password', hint: '设置后生成 .shbk 加密备份；忘记密码将无法恢复。'});
    const b = el('button', 'button', '生成备份'); form.append(b);
    form.onsubmit = async e => { e.preventDefault(); if (!window.confirm('现在生成完整备份？')) return; b.disabled = true; try { const r = await api('/api/admin/system/backups', json('POST', {confirmed: true, password: pw.value})); closeModal(); toast('备份完成：' + r.name); system(); } catch (err) { toast(err.message); b.disabled = false; } };
    modal(form);
  }


  /* ================= 安全防护 ================= */
  async function security() {
    const content = shell('安全防护', 'SECURITY · SHIELD');
    let ov;
    try { ov = await api('/api/admin/security/overview'); } catch (e) { content.append(el('p', 'notice bad', e.message)); return; }
    const K = ov.kinds || {}; const kindName = k => K[k] || k;
    const banBtn = actionButton('手动封禁 IP', () => banForm()); const wlBtn = actionButton('加白名单', () => whitelistForm());
    $('.content-head', content).append(banBtn, wlBtn);
    if (!ov.config.enabled) content.append(el('p', 'notice warn', '自动封禁已关闭：仍记录攻击事件，但不会自动封禁。'));
    const stats = el('div', 'stats');
    [['今日事件', ov.stats.today_events], ['今日来源 IP', ov.stats.today_ips], ['今日新封禁', ov.stats.bans_today], ['封禁中', ov.stats.active_bans]].forEach(([k, v]) => { const s = el('div', 'stat'); s.append(el('small', '', k), el('strong', '', String(v))); stats.append(s); });
    content.append(stats);
    const kinds = Object.entries(ov.today_by_kind || {}).sort((a, b) => b[1] - a[1]);
    if (kinds.length) { const line = el('div', 'tag-row'); kinds.forEach(([k, n]) => line.append(tag(`${kindName(k)} ${n}`, k === 'scan' ? 'bad' : 'info'))); content.append(line); }
    content.append(el('p', 'field-hint', `你当前的 IP：${ov.your_ip || '—'}（管理员使用过的 IP 永不自动封禁）。`));

    const unban = ip => actionButton('解封', async () => { try { await api(`/api/admin/security/bans/${encodeURIComponent(ip)}`, json('DELETE')); toast('已解封 ' + ip); security(); } catch (e) { toast(e.message); } });
    const banNow = ip => actionButton('封禁', () => banForm(ip), 'ghost danger');
    const allow = ip => actionButton('白名单', async () => { if (!window.confirm(`把 ${ip} 加入白名单？白名单内 IP 永不封禁。`)) return; try { await api('/api/admin/security/whitelist', json('POST', {cidr: ip, note: '从攻击排行加入'})); toast('已加入白名单'); security(); } catch (e) { toast(e.message); } });

    const top = el('section', 'panel'); const th = el('div', 'panel-head'); th.append(el('h2', '', `攻击 IP 排行（近 ${ov.days} 天）`)); top.append(th);
    if (!ov.top.length) top.append(el('p', 'field-hint', '暂无安全事件。'));
    else { const w = el('div', 'table-wrap'); w.append(table(['IP', '次数', '类型', '首次', '最近', '状态', '操作'], ov.top.map(r => [
      el('span', 'mono', r.ip), String(r.count), (() => { const d = el('div', 'tag-row'); r.kinds.forEach(k => d.append(tag(kindName(k), k === 'scan' ? 'bad' : 'muted'))); return d; })(), when(r.first_at), when(r.last_at),
      r.whitelisted ? tag('白名单') : (r.banned ? tag('封禁中', 'bad') : tag('未封禁', 'muted')),
      (() => { const a = el('div', 'actions'); a.append(actionButton('事件', () => { ipBox.value = r.ip; loadEvents(); evPanel.scrollIntoView({behavior: 'smooth'}); })); if (!r.whitelisted) a.append(r.banned ? unban(r.ip) : banNow(r.ip), allow(r.ip)); return a; })()
    ]))); top.append(w); }
    content.append(top);

    const bans = el('section', 'panel'); bans.append(el('h2', '', `封禁中（${ov.bans.length}）`));
    if (!ov.bans.length) bans.append(el('p', 'field-hint', '当前没有被封禁的 IP。'));
    else { const w = el('div', 'table-wrap'); w.append(table(['IP', '原因', '方式', '到期', '操作'], ov.bans.map(b => [el('span', 'mono', b.ip), b.reason, b.auto ? tag('自动', 'warn') : tag('手动', 'info'), b.permanent ? '永久' : when(b.until), (() => { const a = el('div', 'actions'); a.append(unban(b.ip)); return a; })()]))); bans.append(w); }
    content.append(bans);

    const evPanel = el('section', 'panel'); const eh = el('div', 'panel-head'); eh.append(el('h2', '', '最近事件'));
    const ipBox = el('input'); ipBox.placeholder = '按 IP 筛选'; ipBox.className = 'filter-input'; ipBox.inputMode = 'decimal';
    const kindSel = el('select'); [['', '全部类型'], ...Object.entries(K)].forEach(([v, t]) => { const o = el('option', '', t); o.value = v; kindSel.append(o); });
    const go = actionButton('筛选', () => loadEvents()); const filters = el('div', 'filters'); filters.append(ipBox, kindSel, go); eh.append(filters); evPanel.append(eh);
    const evBox = el('div', 'table-wrap'); evPanel.append(evBox); content.append(evPanel);
    async function loadEvents() {
      const q = new URLSearchParams({limit: '100'}); if (ipBox.value.trim()) q.set('ip', ipBox.value.trim()); if (kindSel.value) q.set('kind', kindSel.value);
      try { const {items} = await api('/api/admin/security/events?' + q); evBox.replaceChildren(items.length ? table(['时间', 'IP', '类型', '路径', 'UA'], items.map(e => [when(e.created_at), el('span', 'mono', e.ip), tag(e.kind_name, e.kind === 'scan' ? 'bad' : 'muted'), el('span', 'mono clip', e.path), el('span', 'clip', e.ua || '—')])) : el('p', 'field-hint', '没有匹配的事件。')); }
      catch (e) { evBox.replaceChildren(el('p', 'notice bad', e.message)); }
    }
    kindSel.onchange = loadEvents; ipBox.onkeydown = e => { if (e.key === 'Enter') loadEvents(); };
    loadEvents();

    const wl = el('section', 'panel'); wl.append(el('h2', '', `白名单（${ov.whitelist.length}）`));
    if (!ov.whitelist.length) wl.append(el('p', 'field-hint', '白名单为空。可把自己的固定 IP、对接方服务器加入白名单。'));
    else { const w = el('div', 'table-wrap'); w.append(table(['IP / 网段', '备注', '加入时间', '操作'], ov.whitelist.map(x => [el('span', 'mono', x.cidr), x.note || '—', when(x.created_at), (() => { const a = el('div', 'actions'); a.append(actionButton('移除', async () => { if (!window.confirm(`移除白名单 ${x.cidr}？`)) return; try { await api('/api/admin/security/whitelist/remove', json('POST', {cidr: x.cidr})); toast('已移除'); security(); } catch (e) { toast(e.message); } })); return a; })()]))); wl.append(w); }
    content.append(wl);

    const cfg = ov.config; const cf = el('form', 'panel form'); cf.append(el('h2', '', '自动封禁规则'));
    const en = el('label', 'check'); const enabled = el('input'); enabled.type = 'checkbox'; enabled.checked = cfg.enabled; en.append(enabled, el('span', '', '启用自动封禁')); cf.append(en);
    const grid = el('div', 'form-grid'); cf.append(grid);
    const num = (label, key, hint) => field(grid, label, key, {type: 'number', value: cfg[key], hint});
    const win = num('统计时间窗（分钟）', 'window_minutes'); const evt = num('时间窗内安全事件上限', 'event_threshold', '超过即封禁'); const scan = num('时间窗内扫描探测上限', 'scan_threshold', '访问 /.env、/wp-admin、*.php 等');
    const ban = num('封禁时长（分钟）', 'ban_minutes', '0 = 永久'); const rpm = num('单 IP 每分钟请求上限', 'requests_per_minute', '超过记一次「请求过于频繁」'); const keep = num('事件保留天数', 'retention_days', '更早的事件自动清理');
    const save = el('button', 'button', '保存规则'); cf.append(save);
    cf.onsubmit = async e => { e.preventDefault(); try { await api('/api/admin/security/config', json('PUT', {enabled: enabled.checked, window_minutes: Number(win.value), event_threshold: Number(evt.value), scan_threshold: Number(scan.value), ban_minutes: Number(ban.value), requests_per_minute: Number(rpm.value), retention_days: Number(keep.value)})); toast('规则已保存'); } catch (err) { toast(err.message); } };
    content.append(cf);

    const purge = el('section', 'panel'); purge.append(el('h2', '', '清理日志'), el('p', 'field-hint', `当前共 ${ov.stats.total_events} 条事件。封禁记录不受影响。`));
    const pr = el('div', 'actions'); [[7, '清理 7 天前'], [1, '清理 1 天前'], [0, '清空全部']].forEach(([d, t]) => pr.append(actionButton(t, async () => { if (!window.confirm(`确认${t}的安全事件？`)) return; try { const r = await api('/api/admin/security/purge', json('POST', {older_than_days: d})); toast(`已清理 ${r.removed} 条`); security(); } catch (e) { toast(e.message); } }, d === 0 ? 'ghost danger' : 'ghost')));
    purge.append(pr); content.append(purge);
  }
  function banForm(ip = '') {
    const form = el('form', 'form'); form.append(el('h2', '', '封禁 IP'));
    const i = field(form, 'IP 地址', 'ip', {value: ip, required: true, placeholder: '如 203.0.113.7'});
    const m = field(form, '时长', 'm', {options: [['60', '1 小时'], ['1440', '1 天'], ['10080', '7 天'], ['0', '永久']]});
    const r = field(form, '原因（可选）', 'r', {placeholder: '如 恶意刷单'});
    form.append(el('button', 'button', '确认封禁'));
    form.onsubmit = async e => { e.preventDefault(); try { await api('/api/admin/security/bans', json('POST', {ip: i.value.trim(), minutes: Number(m.value), reason: r.value})); closeModal(); toast('已封禁'); security(); } catch (err) { toast(err.message); } };
    modal(form);
  }
  function whitelistForm() {
    const form = el('form', 'form'); form.append(el('h2', '', '加入白名单'));
    const c = field(form, 'IP 或网段', 'cidr', {required: true, placeholder: '如 203.0.113.7 或 203.0.113.0/24', hint: '白名单内的地址永不封禁，已有封禁会同时解除。'});
    const n = field(form, '备注（可选）', 'note');
    form.append(el('button', 'button', '加入白名单'));
    form.onsubmit = async e => { e.preventDefault(); try { await api('/api/admin/security/whitelist', json('POST', {cidr: c.value.trim(), note: n.value})); closeModal(); toast('已加入白名单'); security(); } catch (err) { toast(err.message); } };
    modal(form);
  }

  window.StarharborAdminPages = {upstream, resellers, system, security};
})();
