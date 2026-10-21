(() => {
  'use strict';
  const $ = s => document.querySelector(s);
  const csrf = () => document.querySelector('meta[name=csrf-token]')?.content || '';
  async function call(url, options={}) {
    options.headers = Object.assign({'Content-Type':'application/json','X-CSRF-Token':csrf()}, options.headers||{});
    const r=await fetch(url,options); const d=await r.json();
    if(!r.ok || !d.ok) throw new Error(d.error||'请求失败');
    return d;
  }
  const formData = f => Object.fromEntries(new FormData(f));
  $('#site')?.addEventListener('submit', async e => {
    e.preventDefault(); const form=e.target; const d=formData(form);
    d.enabled=form.elements.enabled.checked; d.indexnow=form.elements.indexnow.checked;
    d.clear_indexnow_key=form.elements.clear_indexnow_key.checked;
    if(d.clear_indexnow_key && d.indexnow_key.trim()) { $('#siteResult').textContent='请在替换密钥与清除密钥中选择一种操作'; return; }
    try {
      const result=await call('/api/admin/seo',{method:'PUT',body:JSON.stringify(d)});
      form.elements.indexnow_key.value=''; form.elements.clear_indexnow_key.checked=false;
      const configured=result.seo.indexnow_key_configured;
      form.elements.indexnow_key.placeholder=configured?'已保存，留空保留原值':'8至128位字母、数字或连字符';
      $('#keyStatus').textContent=configured?'验证密钥已配置':'验证密钥尚未配置';
      $('#siteResult').textContent='已保存，未向搜索引擎发送请求。';
    } catch(x) { $('#siteResult').textContent=x.message; }
  });
  $('#load')?.addEventListener('click', async () => {
    const f=$('#entity'), d=formData(f);
    try { const x=await call(`/api/admin/seo/${encodeURIComponent(d.entity)}/${d.id}`); for(const k of ['title','description','canonical']) f.elements[k].value=x.meta[k]||''; }
    catch(x) { alert(x.message); }
  });
  $('#entity')?.addEventListener('submit', async e => {
    e.preventDefault(); const d=formData(e.target);
    try { await call(`/api/admin/seo/${encodeURIComponent(d.entity)}/${d.id}`,{method:'PUT',body:JSON.stringify(d)}); alert('已保存'); }
    catch(x) { alert(x.message); }
  });
  async function indexnow(dry, confirm) {
    try { const x=await call('/api/admin/seo/indexnow',{method:'POST',body:JSON.stringify({dry_run:dry,confirm})}); $('#result').textContent=JSON.stringify(x.preview||x,null,2); }
    catch(x) { $('#result').textContent=x.message; }
  }
  $('#preview')?.addEventListener('click', () => indexnow(true));
  $('#submit')?.addEventListener('click', () => { if(confirm('确认将本站公开 URL 提交到 IndexNow？')) indexnow(false,'SUBMIT'); });
})();
