(() => {
  'use strict';
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const S = {csrf: '', user: null, categories: [], products: [], cart: [], payments: [], busy: false, auth: 'login', poll: null};
  const money = cents => `¥${(Number(cents || 0) / 100).toFixed(2)}`;
  const statusName = key => ({pending:'等待付款',paid:'等待人工发货',fulfilled:'已全部交付',expired:'已过期',cancelled:'已取消'}[key] || key);
  const element = (tag, className, text) => { const node = document.createElement(tag); if (className) node.className = className; if (text !== undefined) node.textContent = text; return node; };
  function toast(text) { $('#toast').textContent = text; $('#toast').classList.add('show'); setTimeout(() => $('#toast').classList.remove('show'), 3200); }
  function button(text, action, style='button light') { const node = element('button', style, text); node.type='button'; node.onclick=action; return node; }
  async function api(path, options={}) {
    const method = options.method || 'GET'; const headers = {Accept:'application/json', ...(options.headers || {})};
    if (method !== 'GET') { headers['Content-Type']='application/json'; headers['X-CSRF-Token']=S.csrf; }
    const response = await fetch(path, {...options, method, headers, credentials:'same-origin'});
    const data = await response.json().catch(() => ({ok:false,error:'服务器响应格式不正确'}));
    if (!response.ok || data.ok === false) throw Error(data.error || '请求失败');
    return data;
  }
  const post = (path, data, token) => api(path, {method:'POST', body:JSON.stringify(data), headers:token ? {'X-Order-Token':token} : {}});
  const open = selector => $(selector).showModal();
  const savedOrder = () => ({no:sessionStorage.getItem('starharbor_order_no'),token:sessionStorage.getItem('starharbor_order_token'),fingerprint:sessionStorage.getItem('starharbor_order_cart')});
  function saveOrder(no, token) { sessionStorage.setItem('starharbor_order_no',no); if (token) sessionStorage.setItem('starharbor_order_token',token); }
  async function refreshBootstrap() {
    const data = await api('/api/bootstrap'); S.csrf=data.csrf_token; S.user=data.user; S.payments=data.payments || [];
    if (data.shop?.name) $('.brand b').textContent = data.shop.name;
    if (data.shop?.tagline) $('.hero-lede').textContent = data.shop.tagline;
    $('#accountLink').textContent = S.user ? `${S.user.email} · 退出` : '登录 / 注册'; if($('#walletPanel')) $('#walletPanel').classList.toggle('wallet-hidden', !S.user);
    $('#accountOrders').replaceChildren();
    if (S.user) await loadOrders();
    window.dispatchEvent(new CustomEvent('starharbor:bootstrap-refresh', {detail:data}));
  }
  function renderCategories() {
    $('#categorySelect').replaceChildren(new Option('全部类别','')); $('#categoryPills').replaceChildren();
    const all = button('全部', () => { $('#categorySelect').value=''; loadProducts(); }, 'active'); $('#categoryPills').append(all);
    S.categories.forEach(category => {
      $('#categorySelect').append(new Option(category.name,category.id));
      $('#categoryPills').append(button(category.name, event => { $('#categorySelect').value=category.id; $$('#categoryPills button').forEach(node=>node.classList.toggle('active',node===event.currentTarget)); loadProducts(); }, ''));
    });
  }
  async function loadProducts() {
    const query = new URLSearchParams({q:$('#searchInput').value.trim(),category:$('#categorySelect').value});
    const data = await api('/api/products?' + query); S.products=data.items || []; const grid=$('#productGrid'); grid.replaceChildren();
    if (!S.products.length) grid.append(element('p','loading','暂无商品。管理员可在后台添加商品和库存。'));
    S.products.forEach(product => {
      const card=element('article','product-card'); const art=element('div','product-art');
      const meta=element('div','product-meta'); meta.append(element('span','price',money(product.price_cents)),element('span','badge',product.badge || (product.delivery_type==='auto'?'自动交付':'人工服务')));
      const title=element('h3','',product.name); const stock=element('span',product.stock>0?'stock-label in-stock':'stock-label sold-out',product.stock>0?'有货 · '+product.stock:'暂时售罄'); card.append(art,title,element('p','',product.description),stock,meta);
      card.tabIndex=0; card.setAttribute('role','button'); card.setAttribute('aria-label','查看商品：'+product.name);
      card.onclick=()=>showProduct(product.id); card.onkeydown=event=>{if(event.key==='Enter')showProduct(product.id);}; grid.append(card);
    });
  }
  async function showProduct(id) {
    try {
      const {product}=await api('/api/products/'+id); const box=$('#productDetail');box.replaceChildren();
      const art=element('div','detail-art');
      box.append(art,element('h2','',product.name),element('p','',product.description),element('p','',`${money(product.price_cents)} · ${product.delivery_type==='auto'?'付款后自动卡密':'付款后人工处理'} · 剩余 ${product.stock}`));
      const add=button(product.stock ? '加入购物车' : '暂时售罄',()=>{addCart(product);$('#productDialog').close();},'button primary full');add.disabled=!product.stock;box.append(add);
      const link=element('a','','商品详细介绍 / 分享链接');link.href='/products/'+id;box.append(link);open('#productDialog');
    } catch(error){toast(error.message);}
  }
  function addCart(product) {
    const old=S.cart.find(item=>item.product_id===product.id);
    if (old) {if(old.quantity>=product.stock)return toast('超过可售库存');old.quantity++;}
    else S.cart.push({product_id:product.id,name:product.name,price_cents:product.price_cents,quantity:1,stock:product.stock});
    renderCart();toast('已加入购物车');
  }
  function clearPurchasedCart(){ S.cart=[]; renderCart(); sessionStorage.removeItem('starharbor_order_cart'); }
  function renderCart() {
    const list=$('#cartItems');list.replaceChildren();let total=0;
    S.cart.forEach((item,index)=>{
      total+=item.price_cents*item.quantity;const row=element('div','cart-line');const detail=element('div');detail.append(element('p','',item.name),element('small','',`${money(item.price_cents)} × ${item.quantity}`));
      const actions=element('div','actions');actions.append(button('−',()=>{if(item.quantity>1)item.quantity--;else S.cart.splice(index,1);renderCart();},''),button('+',()=>{if(item.quantity<item.stock)item.quantity++;else toast('超过可售库存');renderCart();},''),button('移除',()=>{S.cart.splice(index,1);renderCart();},''));row.append(detail,actions);list.append(row);
    });
    $('#cartCount').textContent=S.cart.reduce((sum,item)=>sum+item.quantity,0);$('#cartTotal').textContent=money(total);
  }
  async function loadOrders() {
    const {items}=await api('/api/orders');const list=$('#accountOrders');list.replaceChildren();
    (items||[]).forEach(order=>list.append(button(`${order.order_no} · ${statusName(order.status)} · ${money(order.total_cents)}`,()=>showOrder(order.order_no),'order-row')));
    if(!items?.length)list.textContent='暂时还没有订单。';
  }
  function paymentChoices(box,total) {
    box.replaceChildren();let checked=false;
    if(S.user && total>0){ const label=element('label'); const radio=document.createElement('input'); radio.type='radio'; radio.name='provider'; radio.value='wallet'; radio.checked=true; checked=true; label.append(radio,` 余额支付（当前余额加载后校验）`); box.append(label); }
    S.payments.forEach(payment=>{
      const label=element('label');const radio=document.createElement('input');radio.type='radio';radio.name='provider';radio.value=payment.id;radio.disabled=!payment.enabled;
      if(payment.enabled && !checked && total>0){radio.checked=true;checked=true;}
      label.append(radio,` ${payment.name}${payment.enabled?'':'（商户未配置/未启用）'}`);box.append(label);
    });
    if(total===0){const label=element('label');const radio=document.createElement('input');radio.type='radio';radio.name='provider';radio.value='free';radio.checked=true;label.append(radio,' 零元商品结账');box.append(label);}
    if(total>0 && !checked)box.append(element('p','notice','当前没有启用的支付渠道，可先创建待支付订单；订单15分钟后释放库存。'));
  }
  function renderOrder(box,order,token,controls=true) {
    box.replaceChildren();box.append(element('h3','',order.order_no),element('p','',`${statusName(order.status)} · ${money(order.total_cents)} · ${order.email}`));
    box.append(element('small','','请保存订单号，使用下单邮箱和查询密码可以再次查看。'));
    (order.items||[]).forEach(item=>box.append(element('p','',`${item.name} × ${item.quantity} · ${money(item.unit_cents)}`)));
    (order.deliveries||[]).forEach(delivery=>{
      const section=element('section','delivery-record');section.append(element('strong','',delivery.product_name));const pre=element('pre','',delivery.content);pre.style.whiteSpace='pre-wrap';section.append(pre,button('复制交付内容',async()=>{try{await navigator.clipboard.writeText(delivery.content);toast('交付内容已复制');}catch(_){toast('请选中文字复制');}}));box.append(section);
    });
    if(order.status==='paid')box.append(element('p','notice','付款已确认，人工交付正在等待管理员处理。'));
    if(controls && order.status==='pending'){
      const choices=element('div','payment-options');paymentChoices(choices,order.total_cents);box.append(choices);
      const paymentResult=element('div');box.append(button('继续付款',async()=>{
        const provider=$('input[name="provider"]:checked',choices)?.value;
        if(!provider)return toast('暂时没有可用支付渠道');
        try{await pay(order.order_no,token,provider,paymentResult);}catch(error){toast(error.message);}
      },'button primary'),button('取消未付款订单',async()=>{
        if(!window.confirm('取消此订单并释放库存？'))return;
        try{const result=await post('/api/orders/'+order.order_no+'/cancel',{},token);renderOrder(box,result.order,token);sessionStorage.removeItem('starharbor_order_cart');toast('订单已取消，库存已释放');}catch(error){toast(error.message);}
      }),paymentResult);
    }
    box.append(button('刷新订单',()=>showOrder(order.order_no,box,token)));
  }
  async function showOrder(no,box=$('#lookupResult'),token=null) {
    try{
      const saved=savedOrder();token=token || (saved.no===no?saved.token:null);
      const data=await api('/api/orders/'+encodeURIComponent(no),{headers:token?{'X-Order-Token':token}:{}});renderOrder(box,data.order,token);
      if(box===$('#lookupResult'))location.hash='lookup';
    }catch(error){toast(error.message);}
  }
  async function pay(no,token,provider,box) {
    if(provider==='wallet'){ const result=await post('/api/orders/'+encodeURIComponent(no)+'/wallet-pay',{}); box.replaceChildren(); if(result.order){ renderOrder(box,result.order,token,false); clearPurchasedCart(); closeCart(); await loadProducts(); await refreshBootstrap(); } return; }
    const result=await post('/api/orders/'+encodeURIComponent(no)+'/checkout',{provider},token);const checkout=result.checkout||{};
    box.replaceChildren();box.append(element('strong','',no));
    if(result.order && ['paid','fulfilled'].includes(result.order.status)){renderOrder(box,result.order,token,false);await loadProducts();return;}
    if(checkout.url){box.append(element('p','','即将转到支付服务商…'));location.assign(checkout.url);return;}
    if(checkout.qr_text){
      box.append(element('p','','请打开对应支付应用扫描下方二维码，付款后点“刷新订单”。'));
      const response=await fetch(`/api/orders/${encodeURIComponent(no)}/qr?provider=${encodeURIComponent(provider)}`,{headers:{'X-Order-Token':token||''},credentials:'same-origin'});
      if(response.ok){const svg=await response.text();const image=element('img');image.src='data:image/svg+xml;base64,'+btoa(svg);image.alt='当前订单支付二维码';image.width=240;image.height=240;box.append(image);}
      const raw=element('pre','',checkout.qr_text);raw.style.cssText='white-space:pre-wrap;word-break:break-all';box.append(raw,button('复制支付链接',async()=>{try{await navigator.clipboard.writeText(checkout.qr_text);toast('已复制');}catch(_){toast('请手动选择支付链接复制');}}));
    }
    box.append(button('刷新订单',()=>showOrder(no,box,token)));
  }
  $('#searchInput').oninput=()=>{clearTimeout(S.searchTimer);S.searchTimer=setTimeout(()=>loadProducts().catch(error=>toast(error.message)),260);};
  $('#categorySelect').onchange=()=>loadProducts().catch(error=>toast(error.message));
  $('#mobileNav').onclick=()=>{const shown=$('.site-header nav').classList.toggle('mobile-open');$('#mobileNav').setAttribute('aria-expanded',String(shown));};
  $$('.site-header nav a').forEach(link=>link.addEventListener('click',()=>{$('.site-header nav').classList.remove('mobile-open');$('#mobileNav').setAttribute('aria-expanded','false');}));
  $('#cartOpen').onclick=()=>{$('#cartDrawer').classList.add('open');$('#scrim').classList.add('show');};
  const closeCart=()=>{$('#cartDrawer').classList.remove('open');$('#scrim').classList.remove('show');};
  $('#cartClose').onclick=closeCart;$('#scrim').onclick=closeCart;$$('[data-close]').forEach(node=>node.onclick=()=>$$('dialog[open]').forEach(dialog=>dialog.close()));
  $('#checkoutOpen').onclick=()=>{
    if(!S.cart.length)return toast('购物车还是空的');
    paymentChoices($('#paymentOptions'),S.cart.reduce((sum,item)=>sum+item.price_cents*item.quantity,0));$('#checkoutResult').replaceChildren();
    if(S.user)$('#checkoutForm [name="email"]').value=S.user.email;open('#checkoutDialog');
  };
  $('#checkoutForm').onsubmit=async event=>{
    event.preventDefault();if(S.busy)return;S.busy=true;
    const form=new FormData(event.currentTarget);const box=$('#checkoutResult');
    try{
      const payload={items:S.cart.map(item=>({product_id:item.product_id,quantity:item.quantity})),email:form.get('email'),lookup_password:form.get('lookup_password'),notes:form.get('notes')};
      const fingerprint=JSON.stringify({items:payload.items,email:payload.email,notes:payload.notes});const saved=savedOrder();let no=saved.fingerprint===fingerprint?saved.no:null;let token=saved.fingerprint===fingerprint?saved.token:null;
      let order;
      if(no && token){const result=await api('/api/orders/'+no,{headers:{'X-Order-Token':token}});if(result.order.status!=='pending'){no=null;token=null;}else order=result.order;}
      if(!no){const created=await post('/api/orders',payload);order=created.order;no=order.order_no;token=created.order_token;saveOrder(no,token);sessionStorage.setItem('starharbor_order_cart',fingerprint);}
      renderOrder(box,order,token);const provider=form.get('provider');
      if(provider){await pay(no,token,provider,box);if(provider==='free'){clearPurchasedCart();closeCart();}}
      else toast('待付款订单已创建，请保存订单号');
    }catch(error){toast(error.message);}finally{S.busy=false;}
  };
  $('#lookupForm').onsubmit=async event=>{
    event.preventDefault();try{const result=await post('/api/orders/lookup',Object.fromEntries(new FormData(event.currentTarget)));saveOrder(result.order.order_no,result.order_token);renderOrder($('#lookupResult'),result.order,result.order_token);}catch(error){toast(error.message);}
  };
  $$('#authDialog [data-auth]').forEach(button=>button.onclick=()=>{
    S.auth=button.dataset.auth;$$('#authDialog [data-auth]').forEach(item=>item.classList.toggle('active',item===button));$('#authTitle').textContent=S.auth==='login'?'欢迎回来':'建立你的星屿档案';
  });
  $('#accountLink').onclick=async event=>{
    event.preventDefault();if(!S.user)return open('#authDialog');
    try{await post('/api/auth/logout',{});await refreshBootstrap();toast('已安全退出');}catch(error){toast(error.message);}
  };
  $('#authForm').onsubmit=async event=>{
    event.preventDefault();try{await post('/api/auth/'+S.auth,Object.fromEntries(new FormData(event.currentTarget)));await refreshBootstrap();$('#authDialog').close();toast(S.auth==='login'?'登录成功':'注册成功');}catch(error){toast(error.message);}
  };
  async function init(){
    try{
      await refreshBootstrap();S.categories=(await api('/api/categories')).items||[];renderCategories();await loadProducts();
      const params=new URLSearchParams(location.search);const saved=savedOrder();
      if(params.get('payment_no') && params.get('token')){
        await post('/api/payments/paypal/return',{payment_no:params.get('payment_no'),token:params.get('token')},saved.token);
        toast('PayPal服务端付款已确认');if(saved.no)await showOrder(saved.no);history.replaceState(null,'','/');
      }
      if(params.get('product') && /^\d+$/.test(params.get('product')))await showProduct(params.get('product'));
      if(params.get('payment_cancelled'))toast('支付已取消，可从查单入口继续付款');
    }catch(error){toast(error.message);}
  }
  renderCart();init();
})();
