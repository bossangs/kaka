(() => {
  'use strict';
  const $ = (s, r=document) => r.querySelector(s);
  const money = c => `¥${(Number(c || 0) / 100).toFixed(2)}`;
  let csrf = '', currentUser = null, generation = 0;
  const recharge = {payload:null, key:null, busy:false};
  let redeemBusy = false;
  const names = {recharge:'人工充值',redeem:'卡密兑换',payment:'余额支付',adjustment:'余额调整',pending:'待处理',approved:'已批准',rejected:'已拒绝'};
  const el = (tag, cls, text) => {const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;};
  function toast(text){const t=$('#toast');if(!t)return;t.textContent=text;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),3200);}
  async function api(path, options={}){
    const method=options.method||'GET', headers={Accept:'application/json',...(options.headers||{})};
    if(method!=='GET'){headers['Content-Type']='application/json';headers['X-CSRF-Token']=csrf;}
    const r=await fetch(path,{...options,method,headers,credentials:'same-origin'});
    const d=await r.json().catch(()=>({ok:false,error:'服务器响应格式不正确'}));
    if(!r.ok||d.ok===false)throw Error(d.error||'请求失败');return d;
  }
  function cents(value){
    const raw=String(value).trim();if(!/^\d+(?:\.\d{1,2})?$/.test(raw))throw Error('金额最多两位小数');
    const [whole, fraction='']=raw.split('.');const result=Number(whole)*100+Number(fraction.padEnd(2,'0'));
    if(!Number.isSafeInteger(result)||result<1||result>10000000)throw Error('充值金额为 ¥0.01 至 ¥100,000.00');return result;
  }
  function render(data){
    $('#walletBalance').textContent=money(data.balance_cents);
    const ledger=$('#walletLedger');ledger.replaceChildren();
    for(const x of data.ledger||[]){const row=el('div','wallet-row');row.append(el('span','',`${names[x.kind]||x.kind} · ${x.reference} · ${x.created_at}`),el('strong','',`${x.amount_cents>=0?'+':''}${money(x.amount_cents)}`));ledger.append(row);}
    if(!data.ledger?.length)ledger.append(el('p','wallet-empty','暂无账本记录。'));
    const requests=$('#walletRecharges');requests.replaceChildren();
    for(const x of data.recharges||[]){const row=el('div','wallet-row');row.append(el('span','',`${x.recharge_no} · ${money(x.amount_cents)} · ${x.created_at}`),el('strong','wallet-status',names[x.status]||x.status));requests.append(row);}
    if(!data.recharges?.length)requests.append(el('p','wallet-empty','暂无充值申请。'));
  }
  function resetIdentity(user){
    const id=user?.id??null;
    if(id!==currentUser){currentUser=id;recharge.payload=null;recharge.key=null;$('#walletRechargeForm')?.reset();$('#walletRedeemForm')?.reset();if($('#walletBalance'))render({balance_cents:0,ledger:[],recharges:[]});}
    $('#walletPanel')?.classList.add('wallet-hidden');
  }
  async function load(boot=null){
    const version=++generation;
    try{
      boot=boot||await api('/api/bootstrap');if(version!==generation)return;
      csrf=boot.csrf_token||'';resetIdentity(boot.user);
      if(!boot.user)return;
      const data=await api('/api/wallet');if(version!==generation)return;
      render(data);$('#walletError').textContent='';$('#walletPanel').classList.remove('wallet-hidden');
    }catch(e){if(version===generation&&$('#walletError'))$('#walletError').textContent=e.message;}
  }
  function init(){
    const form=$('#walletRechargeForm'), redeemForm=$('#walletRedeemForm');if(!form)return;
    form.onsubmit=async event=>{
      event.preventDefault();if(recharge.busy)return;const submit=form.querySelector('button');
      try{
        const f=new FormData(form), payload={amount_cents:cents(f.get('amount')),note:String(f.get('note')||'').trim()};
        if(payload.note.length>1000)throw Error('申请说明最多1000字');
        if(!recharge.payload||JSON.stringify(payload)!==JSON.stringify(recharge.payload)){recharge.payload=payload;recharge.key=crypto.randomUUID();}
        recharge.busy=true;submit.disabled=true;
        await api('/api/wallet/recharges',{method:'POST',body:JSON.stringify({...recharge.payload,idempotency_key:recharge.key})});
        form.reset();recharge.payload=null;recharge.key=null;toast('充值申请已提交；尚未入账，请等待人工核款');await load();
      }catch(e){toast(e.message);}finally{recharge.busy=false;submit.disabled=false;}
    };
    redeemForm.onsubmit=async event=>{
      event.preventDefault();if(redeemBusy)return;const submit=redeemForm.querySelector('button');
      try{const code=String(new FormData(redeemForm).get('code')||'').trim();if(!code)throw Error('请输入卡密');redeemBusy=true;submit.disabled=true;await api('/api/wallet/redeem',{method:'POST',body:JSON.stringify({code})});redeemForm.reset();toast('卡密兑换成功');await load();}
      catch(e){toast(e.message);}finally{redeemBusy=false;submit.disabled=false;}
    };
    const topup=$('#walletTopupForm');
    if(topup)topup.onsubmit=async event=>{
      event.preventDefault();const submit=topup.querySelector('button');if(submit.disabled)return;
      try{const amount_cents=cents(new FormData(topup).get('amount'));submit.disabled=true;submit.setAttribute('aria-busy','true');
        const result=await api('/api/wallet/topups',{method:'POST',body:JSON.stringify({amount_cents})});topup.reset();
        if(window.StarharborPay)await window.StarharborPay.showOrder(result.order.order_no,result.order_token);toast('充值订单已创建，请选择支付方式');
      }catch(e){toast(e.message);}finally{submit.disabled=false;submit.removeAttribute('aria-busy');}
    };
    load();
  }
  window.addEventListener('starharbor:bootstrap-refresh', event=>{resetIdentity(event.detail?.user);load(event.detail?.csrf_token?event.detail:null);});
  window.addEventListener('load',init);
})();
