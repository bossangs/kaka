(() => {
  const $ = s => document.querySelector(s), json = r => r.json();
  const csrf = () => document.querySelector('meta[name=csrf-token]')?.content || '';
  async function call(url, options={}) { options.headers = Object.assign({'Content-Type':'application/json','X-CSRF-Token':csrf()}, options.headers||{}); const r=await fetch(url,options); const d=await json(r); if(!r.ok) throw new Error(d.error||'请求失败'); return d; }
  const formData = f => Object.fromEntries(new FormData(f));
  $('#site')?.addEventListener('submit', async e => { e.preventDefault(); const d=formData(e.target); d.enabled=!!e.target.enabled.checked; d.indexnow=!!e.target.indexnow.checked; try { await call('/api/admin/seo',{method:'PUT',body:JSON.stringify(d)}); alert('已保存'); } catch(x) { alert(x.message); } });
  $('#load')?.addEventListener('click', async () => { const f=$('#entity'), d=formData(f); try { const x=await call(`/api/admin/seo/${encodeURIComponent(d.entity)}/${d.id}`); for(const k of ['title','description','canonical']) f[k].value=x.meta[k]||''; } catch(x) { alert(x.message); } });
  $('#entity')?.addEventListener('submit', async e => { e.preventDefault(); const d=formData(e.target); try { await call(`/api/admin/seo/${encodeURIComponent(d.entity)}/${d.id}`,{method:'PUT',body:JSON.stringify(d)}); alert('已保存'); } catch(x) { alert(x.message); } });
  async function indexnow(dry, confirm) { try { const x=await call('/api/admin/seo/indexnow',{method:'POST',body:JSON.stringify({dry_run:dry,confirm})}); $('#result').textContent=JSON.stringify(x.preview||x,null,2); } catch(x) { $('#result').textContent=x.message; } }
  $('#preview')?.addEventListener('click', () => indexnow(true));
  $('#submit')?.addEventListener('click', () => { if(confirm('确认提交公开 URL 到 IndexNow？')) indexnow(false,'SUBMIT'); });
})();
