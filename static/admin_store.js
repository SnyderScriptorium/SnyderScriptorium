(function(){
  'use strict';
  let editingId=null;
  let allProducts=[];
  let productPage=1, productPages=1, productTotal=0, allGenres=[], loadSequence=0, searchTimer=null;
  const filters={q:'',genre:'all',letter:'all',status:'all'};
  const esc=v=>{const d=document.createElement('div');d.textContent=v==null?'':String(v);return d.innerHTML;};
  async function api(url,options={}){
    const ctrl=new AbortController();
    const timer=setTimeout(()=>ctrl.abort(),15000);
    try{
    const r=await fetch(url,{credentials:'same-origin',headers:{'Content-Type':'application/json',...(options.headers||{})},...options,signal:ctrl.signal});
    const ct=r.headers.get('content-type')||'';
    if(!ct.includes('application/json'))
      throw new Error('Your admin login expired — refresh the page and log in again, then retry.');
    const data=await r.json();
    if(!r.ok)throw new Error(data.error||`Request failed (${r.status})`);
    clearTimeout(timer);
    return data;
    }catch(e){clearTimeout(timer);if(e.name==='AbortError')throw new Error('Request timed out after 15 seconds — check your connection and try again.');throw e;}
  }
  function mount(){
    const mount=document.getElementById('storeAdminMount'); if(!mount||mount.dataset.ready==='1')return;
    mount.dataset.ready='1';
    mount.innerHTML=`
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <button type="button" id="storeTabBooks">Books</button>
        <button type="button" class="light" id="storeTabEmail">Email list</button>
      </div>
      <div id="storePaneBooks">
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
        <button type="button" id="storeBookTabAdd">Add Book</button>
        <button type="button" class="light" id="storeBookTabList">Book List</button>
      </div>
      <div id="storeBookPaneAdd">
        <div class="preview">
          <h3 class="section-title" id="storeFormHeading">Add a Book to the Store</h3>
          <p class="note">These are finished books for sale. Your Manuscripts Studio books remain separate.</p>
          <label>Title</label><input id="storeTitle" type="text">
          <label>Author</label><input id="storeAuthor" type="text" value="K. W. Snyder">
          <label>Description</label><textarea id="storeDescription" style="min-height:180px"></textarea>
          <div class="two"><div><label>Price (USD)</label><input id="storePrice" type="text" inputmode="decimal" placeholder="0.00"></div><div><label>Format</label><select id="storeFormat"><option>Paperback</option><option>Hardcover</option><option>eBook</option><option>Other</option></select></div></div>
          <div class="two"><div><label>ISBN</label><input id="storeIsbn" type="text"></div><div><label>Stock Quantity</label><input id="storeStock" type="number" min="0" step="1" value="0"></div></div>
          <label>Book Photo</label><input id="storePhoto" type="file" accept="image/png,image/jpeg,image/gif,image/webp">
          <img id="storePhotoPreview" alt="Photo preview" style="display:none;max-width:160px;margin-top:6px;border:1px solid #C9B78F;border-radius:4px">
          <label>More Photos <span class="note">(optional — up to 6; customers swipe through them like eBay)</span></label><input id="storePhotos" type="file" multiple accept="image/png,image/jpeg,image/gif,image/webp">
          <div id="storePhotosPreview" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px"></div>
          <div id="storeGalleryExisting" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px"></div>
          <label>Cover Image URL <span class="note">(optional — paste a link instead of uploading)</span></label><input id="storeCover" type="url" placeholder="https://...">
          <div class="two"><div><label>Section</label><select id="storeCategory"><option>Antique</option><option selected>Vintage</option><option>Used</option><option>New</option></select></div><div><label>Genre <span class="note">(used under New — e.g. Mystery)</span></label><input id="storeGenre" type="text" list="storeGenreList" placeholder="e.g. Mystery"><datalist id="storeGenreList"></datalist></div></div>
          <label>Status</label><select id="storeStatus"><option value="draft">Draft</option><option value="active">Active — show on the store</option><option value="archived">Archived</option></select>
          <div class="two"><div><label>Sale Type</label><select id="storeSaleType"><option value="one_time">One-time — leaves the store when sold out</option><option value="repeat">Repeat seller — stays listed as backorder</option></select></div><div><label>Condition</label><select id="storeCondition"><option value="used" selected>Used</option><option value="new">New</option></select></div></div>
          <div class="two"><div><label>Publisher</label><input id="storePublisher" type="text"></div><div><label>Publication Year</label><input id="storePubYear" type="text" inputmode="numeric"></div></div>
          <label>Edition</label><input id="storeEdition" type="text">
          <label>Condition Notes</label><textarea id="storeConditionNotes" style="min-height:60px"></textarea>
          <label>Notes <span class="note">(private — never shown to customers)</span></label><textarea id="storeNotes" style="min-height:60px"></textarea>
          <div class="actions"><button type="button" id="storeSaveButton">Add Book</button><button type="button" class="light" id="storeClearButton">Clear</button></div>
        </div>
        </div>
      <div id="storeBookPaneList" style="display:none">
        <div class="preview">
          <h3 class="section-title">Books in the Store</h3>
          <p class="note">Drafts stay hidden from customers. Active books appear on The Scriptorium shelves.</p>
          <div id="storeFilterBar" style="margin-bottom:10px">
            <input id="storeSearch" type="search" placeholder="Search title, author, ISBN…" style="width:100%;box-sizing:border-box;margin-bottom:8px">
            <div id="storeStatusPills" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px"></div>
            <div id="storeGenrePills" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px"></div>
            <div id="storeLetterRow" style="display:flex;gap:4px;flex-wrap:wrap;margin-bottom:8px"></div>
            <p class="note" id="storeFilterCount" style="margin:0"></p>
          </div>
          <div id="storeProductList" class="list"><p class="note">Loading...</p></div>
        </div>
      </div>
      </div>
      <div id="storePaneEmail" style="display:none">
        <div class="preview">
          <h3 class="section-title">Email list</h3>
          <p class="note">Free &ldquo;new arrivals&rdquo; subscribers. The storefront signup form feeds this list; paste the paper-sheet emails below, one per line, to add them too.</p>
          <div class="actions" style="margin-top:0"><button type="button" class="light" id="storeSubRefresh">Refresh list</button></div>
          <p class="note" id="storeSubCount" style="margin:8px 0 0">&mdash;</p>
          <div id="storeSubList" class="list" style="margin-top:10px;max-height:220px;overflow:auto"></div>
          <label>Add emails from the paper signup sheet</label>
          <textarea id="storeBulkEmails" placeholder="one email per line" style="min-height:70px"></textarea>
          <div class="actions"><button type="button" class="light" id="storeSubAdd">Add to list</button></div>
          <label>Weekly digest &mdash; subject</label>
          <input id="storeDigestSubject" placeholder="This week&rsquo;s new arrivals">
          <label>Weekly digest &mdash; body</label>
          <textarea id="storeDigestBody" style="min-height:150px" placeholder="New books + new posts this week&hellip;"></textarea>
          <div class="actions"><button type="button" id="storeDigestSend">Send digest to all subscribers</button></div>
          <p class="note">Sends one plain-text email per subscriber through Resend, with an unsubscribe link.</p>
        </div>
      </div>`;
    const photoInput=document.getElementById('storePhoto');
    photoInput.addEventListener('change',()=>{
      const f=photoInput.files[0]; const prev=document.getElementById('storePhotoPreview');
      if(f){prev.src=URL.createObjectURL(f);prev.style.display='block';}
      else{prev.src='';prev.style.display='none';}
    });
    const multiInput=document.getElementById('storePhotos');
    multiInput.addEventListener('change',()=>{
      const wrap=document.getElementById('storePhotosPreview'); wrap.innerHTML='';
      [...multiInput.files].forEach(f=>{
        const img=document.createElement('img');
        img.src=URL.createObjectURL(f); img.alt='New photo preview';
        img.style.cssText='width:72px;height:72px;object-fit:cover;border:1px solid #C9B78F;border-radius:4px';
        wrap.appendChild(img);
      });
    });
    const searchInput=document.getElementById('storeSearch');
    searchInput.addEventListener('input',()=>{filters.q=searchInput.value.trim().toLowerCase();productPage=1;clearTimeout(searchTimer);searchTimer=setTimeout(()=>load(1),220);});
    document.getElementById('storeSaveButton').addEventListener('click',save);
    document.getElementById('storeClearButton').addEventListener('click',clearForm);
    document.getElementById('storeTabBooks').addEventListener('click',()=>setStoreTab('books'));
    document.getElementById('storeTabEmail').addEventListener('click',()=>setStoreTab('email'));
    const bta=document.getElementById('storeBookTabAdd'), btl=document.getElementById('storeBookTabList');
    if(bta)bta.addEventListener('click',()=>setStoreBookTab('add'));
    if(btl)btl.addEventListener('click',()=>setStoreBookTab('list'));
    try{const sbt=localStorage.getItem('storeBookTab');if(sbt==='list')setStoreBookTab('list');}catch(_){}
    document.getElementById('storeSubRefresh').addEventListener('click',loadSubscribers);
    document.getElementById('storeSubAdd').addEventListener('click',addSubscribers);
    document.getElementById('storeDigestSend').addEventListener('click',sendDigest);
    try{const _st=localStorage.getItem('storeAdminTab');if(_st==='email')setStoreTab('email');}catch(_){}
    // Autosave form draft on every input so refreshes don't lose work
    ['storeTitle','storeAuthor','storeDescription','storePrice','storeIsbn','storeCover','storeGenre','storeStock','storePublisher','storePubYear','storeEdition','storeConditionNotes','storeNotes'].forEach(id=>{const el=document.getElementById(id);if(el)el.addEventListener('input',saveFormDraft);});
    ['storeFormat','storeCategory','storeStatus','storeSaleType','storeCondition'].forEach(id=>{const el=document.getElementById(id);if(el)el.addEventListener('change',saveFormDraft);});
    if(restoreFormDraft()&&window.showStatus)window.showStatus('Restored your unsaved book entry.');
  }
  const FORM_KEY='scriptorium_store_form_draft';
  function saveFormDraft(){
    if(editingId)return; // don't autosave when editing existing book
    try{
      const d={};
      ['storeTitle','storeAuthor','storeDescription','storePrice','storeIsbn','storeCover','storeGenre','storePublisher','storePubYear','storeEdition','storeConditionNotes','storeNotes'].forEach(id=>{const el=document.getElementById(id);if(el)d[id]=el.value;});
      ['storeFormat','storeCategory','storeStatus','storeSaleType','storeCondition'].forEach(id=>{const el=document.getElementById(id);if(el)d[id]=el.value;});
      const sq=document.getElementById('storeStock');if(sq)d['storeStock']=sq.value;
      localStorage.setItem(FORM_KEY,JSON.stringify(d));
    }catch(e){}
  }
  function restoreFormDraft(){
    try{
      const raw=localStorage.getItem(FORM_KEY);
      if(!raw)return false;
      const d=JSON.parse(raw);
      let has=false;
      Object.keys(d).forEach(id=>{const el=document.getElementById(id);if(el&&d[id]){el.value=d[id];has=true;}});
      return has;
    }catch(e){return false;}
  }
  function clearFormDraft(){try{localStorage.removeItem(FORM_KEY);}catch(e){}}
  function clearForm(){
    editingId=null;
    clearFormDraft();
    document.getElementById('storeFormHeading').textContent='Add a Book to the Store';
    document.getElementById('storeSaveButton').textContent='Add Book';
    ['storeTitle','storeDescription','storeIsbn','storeCover'].forEach(id=>document.getElementById(id).value='');
    document.getElementById('storePhoto').value='';
    const prev0=document.getElementById('storePhotoPreview'); prev0.src=''; prev0.style.display='none';
    document.getElementById('storePhotos').value='';
    document.getElementById('storePhotosPreview').innerHTML='';
    document.getElementById('storeGalleryExisting').innerHTML='';
    document.getElementById('storeAuthor').value='K. W. Snyder';
    document.getElementById('storePrice').value='';
    document.getElementById('storeStock').value='0';
    document.getElementById('storeCategory').value='Vintage';
    document.getElementById('storeGenre').value='';
    document.getElementById('storeFormat').value='Paperback';
    document.getElementById('storeStatus').value='draft';
    document.getElementById('storeSaleType').value='one_time';
    document.getElementById('storeCondition').value='used';
    document.getElementById('storePublisher').value='';
    document.getElementById('storePubYear').value='';
    document.getElementById('storeEdition').value='';
    document.getElementById('storeConditionNotes').value='';
    document.getElementById('storeNotes').value='';
  }
  function fill(p){
    editingId=p.id;
    if(typeof setStoreBookTab==='function')setStoreBookTab('add');
    document.getElementById('storeFormHeading').textContent='Edit Book';
    document.getElementById('storeSaveButton').textContent='Save Book Changes';
    document.getElementById('storeTitle').value=p.title||'';
    document.getElementById('storeAuthor').value=p.author||'';
    document.getElementById('storeDescription').value=p.description||'';
    document.getElementById('storePrice').value=p.price||'';
    document.getElementById('storeFormat').value=p.format||'Paperback';
    document.getElementById('storeIsbn').value=p.isbn||'';
    document.getElementById('storeStock').value=p.stock_quantity??0;
    document.getElementById('storeCover').value=p.cover_image_url||'';
    document.getElementById('storePhoto').value='';
    const prev=document.getElementById('storePhotoPreview');
    if(p.cover_image_url){prev.src=p.cover_image_url;prev.style.display='block';}
    else{prev.src='';prev.style.display='none';}
    const ex=document.getElementById('storeGalleryExisting'); ex.innerHTML='';
    (p.images||[]).forEach(img=>{
      const d=document.createElement('div');
      d.style.cssText='position:relative;width:72px;height:72px';
      const thumb=document.createElement('img');
      thumb.src=img.image_url; thumb.alt='Gallery photo';
      thumb.style.cssText='width:72px;height:72px;object-fit:cover;border:1px solid #C9B78F;border-radius:4px';
      const x=document.createElement('button');
      x.type='button'; x.textContent='×'; x.title='Remove this photo';
      x.style.cssText='position:absolute;top:-8px;right:-8px;width:22px;height:22px;border-radius:50%;border:1px solid #8a6d3b;background:#fff;color:#8a6d3b;font-weight:bold;cursor:pointer;line-height:1';
      x.addEventListener('click',()=>window.deleteStoreImage(img.id));
      d.appendChild(thumb); d.appendChild(x); ex.appendChild(d);
    });
    document.getElementById('storePhotos').value='';
    document.getElementById('storePhotosPreview').innerHTML='';
    const catSel=document.getElementById('storeCategory');
    const cat=p.category||'Vintage';
    if(![...catSel.options].some(o=>o.value===cat)){
      const opt=document.createElement('option');opt.value=cat;opt.textContent=cat+' (legacy)';catSel.appendChild(opt);
    }
    catSel.value=cat;
    document.getElementById('storeGenre').value=p.genre||'';
    document.getElementById('storeStatus').value=p.status||'draft';
    document.getElementById('storeSaleType').value=p.sale_type||'one_time';
    document.getElementById('storeCondition').value=p.condition||'used';
    document.getElementById('storePublisher').value=p.publisher||'';
    document.getElementById('storePubYear').value=p.publication_year||'';
    document.getElementById('storeEdition').value=p.edition||'';
    document.getElementById('storeConditionNotes').value=p.condition_notes||'';
    document.getElementById('storeNotes').value=p.notes||'';
    document.getElementById('storeTitle').focus();
  }
  function pillButton(label,active){
    const b=document.createElement('button');
    b.type='button'; b.textContent=label;
    b.style.cssText='padding:4px 10px;border-radius:999px;border:1px solid #C9B78F;background:'+(active?'#8a6d3b':'#fff')+';color:'+(active?'#fff':'#5C4033')+';cursor:pointer;font-size:.85rem';
    return b;
  }
  function linkButton(label,active){
    const b=document.createElement('button');
    b.type='button'; b.textContent=label;
    b.style.cssText='display:block;width:100%;text-align:left;break-inside:avoid;background:'+(active?'#8a6d3b':'none')+';border:0;border-radius:4px;padding:3px 6px;margin:0 0 2px;color:'+(active?'#fff':'#5C4033')+';cursor:pointer;font-size:.85rem;text-decoration:'+(active?'none':'underline')+';text-underline-offset:2px';
    return b;
  }
  let storeTab='books';
  function setStoreTab(t){
    storeTab=t;
    const pb=document.getElementById('storePaneBooks'), pe=document.getElementById('storePaneEmail');
    if(pb)pb.style.display=(t==='books'?'':'none');
    if(pe)pe.style.display=(t==='email'?'':'none');
    const bb=document.getElementById('storeTabBooks'), be=document.getElementById('storeTabEmail');
    if(bb)bb.className=(t==='books'?'':'light');
    if(be)be.className=(t==='email'?'':'light');
    if(t==='email')loadSubscribers();
    try{localStorage.setItem('storeAdminTab',t);}catch(_){}
  }
  let storeBookTab='add';
  function setStoreBookTab(t){
    storeBookTab=t;
    const pa=document.getElementById('storeBookPaneAdd'), pl=document.getElementById('storeBookPaneList');
    if(pa)pa.style.display=(t==='add'?'':'none');
    if(pl)pl.style.display=(t==='list'?'':'none');
    const ba=document.getElementById('storeBookTabAdd'), bl=document.getElementById('storeBookTabList');
    if(ba)ba.className=(t==='add'?'':'light');
    if(bl)bl.className=(t==='list'?'':'light');
    try{localStorage.setItem('storeBookTab',t);}catch(_){}
  }
  async function loadSubscribers(){
    const wrap=document.getElementById('storeSubList'); if(!wrap)return;
    wrap.innerHTML='<p class="note">Loading...</p>';
    try{
      const subs=await api('/api/store/admin/subscribers');
      const cnt=document.getElementById('storeSubCount');
      if(cnt)cnt.textContent=subs.length+' subscriber'+(subs.length===1?'':'s');
      wrap.innerHTML=subs.length?subs.map(s=>'<div class="card" style="padding:8px 12px"><div><h3 style="font-size:1rem;margin:0">'+esc(s.email)+'</h3><small>since '+esc(s.subscribed_at||'')+'</small></div></div>').join(''):'<p class="note">No subscribers yet.</p>';
    }catch(e){ wrap.innerHTML='<p class="note">Could not load the list.</p>'; if(window.showStatus)window.showStatus(e.message,true); }
  }
  async function addSubscribers(){
    const box=document.getElementById('storeBulkEmails');
    const raw=(box.value||'').trim();
    if(!raw){ if(window.showStatus)window.showStatus('Paste at least one email address first.',true); return; }
    try{
      const data=await api('/api/store/admin/subscribers',{method:'POST',body:JSON.stringify({emails:raw})});
      if(window.showStatus)window.showStatus('Added '+data.added+' email'+(data.added===1?'':'s')+' to the list.');
      box.value='';
      loadSubscribers();
    }catch(e){ if(window.showStatus)window.showStatus(e.message,true); }
  }
  async function sendDigest(){
    const subject=document.getElementById('storeDigestSubject').value.trim();
    const body=document.getElementById('storeDigestBody').value.trim();
    if(!subject||!body){ if(window.showStatus)window.showStatus('Subject and body are both required.',true); return; }
    if(!confirm('Send this digest to all subscribers now?'))return;
    try{
      const data=await api('/api/store/admin/digest',{method:'POST',body:JSON.stringify({subject:subject,body:body})});
      if(window.showStatus)window.showStatus('Digest sent: '+data.sent+' sent, '+data.failed+' failed.');
    }catch(e){ if(window.showStatus)window.showStatus(e.message,true); }
  }
  function buildFilterControls(){
    const statusWrap=document.getElementById('storeStatusPills');
    if(statusWrap){
      statusWrap.innerHTML='';
      [['all','All'],['draft','Drafts'],['active','Published'],['archived','Archived']].forEach(pair=>{
        const b=pillButton(pair[1],filters.status===pair[0]);
        b.addEventListener('click',()=>{filters.status=pair[0];filters.genre='all';filters.letter='all';filters.q='';const si=document.getElementById('storeSearch');if(si)si.value='';productPage=1;load(1);});
        statusWrap.appendChild(b);
      });
    }
    const genreWrap=document.getElementById('storeGenrePills');
    if(genreWrap){
      genreWrap.innerHTML='';
      genreWrap.style.cssText='columns:130px;column-gap:14px;margin-bottom:8px';
      [['all','All']].concat(allGenres.map(g=>[g,g])).forEach(pair=>{
        const b=linkButton(pair[1],filters.genre===pair[0]);
        b.addEventListener('click',()=>{filters.genre=pair[0];productPage=1;load(1);});
        genreWrap.appendChild(b);
      });
    }
    const letterWrap=document.getElementById('storeLetterRow');
    if(letterWrap){
      letterWrap.innerHTML='';
      letterWrap.style.cssText='display:flex;gap:2px;flex-wrap:wrap;margin-bottom:8px';
      const letters='ABCDEFGHIJKLMNOPQRSTUVWXYZ'.split('');
      [['all','All']].concat(letters.map(l=>[l,l])).forEach(pair=>{
        const active=filters.letter===pair[0];
        const b=document.createElement('button');
        b.type='button'; b.textContent=pair[1];
        b.style.cssText='background:'+(active?'#8a6d3b':'none')+';border:0;border-radius:4px;padding:3px 7px;margin:0;color:'+(active?'#fff':'#5C4033')+';cursor:pointer;font-size:.85rem;text-decoration:'+(active?'none':'underline')+';text-underline-offset:2px';
        b.addEventListener('click',()=>{filters.letter=pair[0];productPage=1;load(1);});
        letterWrap.appendChild(b);
      });
    }
  }
  function renderList(){
    const list=document.getElementById('storeProductList'); if(!list)return;
    const items=allProducts;
    const count=document.getElementById('storeFilterCount');
    if(count)count.textContent=productTotal+' matching book'+(productTotal===1?'':'s')+' · Page '+productPage+' of '+productPages;
    list.innerHTML=productTotal?'':'<p class="note">'+(filters.q||filters.genre!=='all'||filters.letter!=='all'||filters.status!=='all'?'No books match these filters.':'No books have been added to the store yet. Add your first finished book on the left.')+'</p>';
    items.forEach(p=>{
      const card=document.createElement('div'); card.className='card';
      const status=p.status||'draft';
      card.innerHTML=`<div style="flex:1"><h3>${esc(p.title)}</h3><small>${esc(p.author||'')} · ${esc(p.format||'')} · $${esc(p.price||'0.00')} · <strong>${esc(status)}</strong> · Section: ${esc(p.section||p.category||'—')}${p.genre?(' · Genre: '+esc(p.genre)):''}</small><p>${esc((p.description||'').slice(0,180))}${(p.description||'').length>180?'…':''}</p><small>ISBN: ${esc(p.isbn||'—')} · Stock: ${esc(p.stock_quantity??0)} · 👁 ${esc(p.view_count??0)} views / ${esc(p.unique_visitors??0)} visitors</small></div><div class="small-actions"><button type="button" onclick="window.editStoreProduct(${p.id})">Edit</button><button type="button" class="gold" onclick="window.viewStoreProduct('${esc(p.slug)}')">View</button>${status!=='archived'?'<button type="button" class="danger" onclick="window.archiveStoreProduct('+p.id+')">Archive</button>':''}<button type="button" class="danger" onclick="window.deleteStoreProduct(${p.id})">Delete</button></div>`;
      list.appendChild(card);
    });
    if(productPages>1){
      const nav=document.createElement('div');
      nav.style.cssText='display:flex;gap:6px;flex-wrap:wrap;margin-top:12px;align-items:center';
      const addPageButton=(label,page,disabled,active)=>{
        const b=pillButton(label,active);
        b.disabled=!!disabled;
        if(disabled)b.style.opacity='.45';
        b.addEventListener('click',()=>{if(!disabled){productPage=page;load(page);window.scrollTo({top:0,behavior:'smooth'});}});
        nav.appendChild(b);
      };
      addPageButton('‹ Previous',Math.max(1,productPage-1),productPage===1,false);
      const start=Math.max(1,Math.min(productPage-2,productPages-4));
      const end=Math.min(productPages,Math.max(5,productPage+2));
      for(let i=start;i<=end;i++)addPageButton(String(i),i,false,productPage===i);
      addPageButton('Next ›',Math.min(productPages,productPage+1),productPage===productPages,false);
      const info=document.createElement('span');
      info.className='note';
      info.textContent=productTotal+' matching books';
      info.style.marginLeft='8px';
      nav.appendChild(info);
      list.appendChild(nav);
    }
  }
  async function load(page){
    if(page)productPage=page;
    mount();
    const list=document.getElementById('storeProductList'); if(!list)return;
    const requestId=++loadSequence;
    list.innerHTML='<p class="note">Loading books...</p>';
    try{
      const params=new URLSearchParams({page:String(productPage),per_page:'15',status:filters.status});
      if(filters.q)params.set('q',filters.q);
      if(filters.genre!=='all')params.set('genre',filters.genre);
      if(filters.letter!=='all')params.set('letter',filters.letter);
      const res=await api('/api/store/admin/products?'+params.toString());
      if(requestId!==loadSequence)return;
      allProducts=res.products||res;
      productPage=Number(res.page)||1;
      productPages=Math.max(1,Number(res.pages)||1);
      productTotal=Number(res.total)||0;
      allGenres=Array.isArray(res.genres)?res.genres:[...new Set(allProducts.map(p=>(p.genre||'').trim()).filter(Boolean))].sort((a,b)=>a.localeCompare(b));
      const dl=document.getElementById('storeGenreList');
      if(dl)dl.innerHTML=allGenres.map(g=>`<option value="${esc(g)}">`).join('');
      buildFilterControls();
      renderList();
      if(allProducts.length){
        const ids=allProducts.map(p=>p.id).filter(Boolean).join(',');
        api('/api/store/admin/product-stats?ids='+encodeURIComponent(ids)).then(statsRes=>{
          if(requestId!==loadSequence)return;
          const stats=statsRes.stats||{};
          allProducts=allProducts.map(p=>{const s=stats[String(p.id)]||{};return {...p,view_count:s.views||0,unique_visitors:s.uniques||0};});
          renderList();
        }).catch(()=>{});
      }
    }catch(e){if(requestId===loadSequence)list.innerHTML=`<p class="note">${esc(e.message)}</p>`;}
  }
  async function fileToUpload(file){
    // Shrink phone photos so they clear the 5 MB server limit.
    let bitmap=null;
    try{bitmap=await createImageBitmap(file);}catch(_){return file;}
    const MAX=1600;
    let w=bitmap.width,h=bitmap.height;
    if(Math.max(w,h)<=MAX&&file.size<=4500000){bitmap.close();return file;}
    const scale=Math.min(1,MAX/Math.max(w,h));
    w=Math.max(1,Math.round(w*scale));h=Math.max(1,Math.round(h*scale));
    const canvas=document.createElement('canvas');canvas.width=w;canvas.height=h;
    canvas.getContext('2d').drawImage(bitmap,0,0,w,h);
    bitmap.close();
    const blob=await new Promise(res=>{try{canvas.toBlob(res,'image/jpeg',0.85);}catch(_){res(null);}});
    if(!blob)return file;
    return new File([blob],String(file.name||'photo').replace(/\.[^.]+$/,'')+'.jpg',{type:'image/jpeg'});
  }
  async function save(){
    const button=document.getElementById('storeSaveButton');
    if(button&&button.disabled)return;
    if(button){button.disabled=true;button.textContent='Saving…';}
    try{
      const titleEl=document.getElementById('storeTitle'),priceEl=document.getElementById('storePrice');
      if(!titleEl||!priceEl)throw new Error('Form not loaded properly — refresh the page and try again.');
      const title=titleEl.value.trim(); if(!title)throw new Error('Give the book a title first.');
      const priceVal=priceEl.value.replace(/[$,\\s]/g,'').trim();
      if(!priceVal)throw new Error('Put a price in the Price field first.');
      if(!Number.isFinite(Number(priceVal))||Number(priceVal)<0)throw new Error('Price must be a number, like 9.25.');
      const fd=new FormData();
      fd.append('title',title);fd.append('price',priceVal);
      fd.append('author',document.getElementById('storeAuthor').value.trim());
      fd.append('description',document.getElementById('storeDescription').value.trim());
      fd.append('format',document.getElementById('storeFormat').value);
      fd.append('isbn',document.getElementById('storeIsbn').value.trim());
      fd.append('stock_quantity',document.getElementById('storeStock').value);
      const url=document.getElementById('storeCover').value.trim();if(url)fd.append('cover_image_url',url);
      fd.append('category',document.getElementById('storeCategory').value.trim()||'Vintage');
      fd.append('genre',document.getElementById('storeGenre').value.trim());
      fd.append('status',document.getElementById('storeStatus').value);
      fd.append('sale_type',document.getElementById('storeSaleType').value);
      fd.append('condition',document.getElementById('storeCondition').value);
      fd.append('publisher',document.getElementById('storePublisher').value.trim());
      fd.append('publication_year',document.getElementById('storePubYear').value.trim());
      fd.append('edition',document.getElementById('storeEdition').value.trim());
      fd.append('condition_notes',document.getElementById('storeConditionNotes').value.trim());
      fd.append('notes',document.getElementById('storeNotes').value.trim());
      const f=document.getElementById('storePhoto').files[0];if(f)fd.append('photo',await fileToUpload(f));
      for(const g of [...document.getElementById('storePhotos').files])fd.append('photos',await fileToUpload(g));
      const wasEditing=!!editingId;
      const r=await fetch(wasEditing?'/api/store/admin/products/'+editingId:'/api/store/admin/products',{method:wasEditing?'PUT':'POST',credentials:'same-origin',body:fd});
      const ct=r.headers.get('content-type')||'';
      if(!ct.includes('application/json'))throw new Error('Your admin login may have expired — refresh the page and log in again, then retry.');
      const data=await r.json();
      if(!r.ok||data.success===false)throw new Error(data.error||'Could not save the book ('+r.status+').');
      clearForm();await load();
      if(window.showStatus)window.showStatus(data.photo_warning?'Book saved, but the photo was not: '+data.photo_warning:(wasEditing?'Book updated.':'Book added to The Scriptorium Store.'));
    }catch(e){
      const message=e&&e.message?e.message:'The book could not be saved. Please try again.';
      if(window.showStatus)window.showStatus(message,true);else alert(message);
    }finally{
      if(button){button.disabled=false;button.textContent=editingId?'Save Changes':'Add Book';}
    }
  }
  async function edit(id){try{fill(await api(`/api/store/admin/products/${id}`));}catch(e){window.showStatus&&window.showStatus(e.message,true);}}
  async function archive(id){if(!confirm('Archive this book? It will no longer appear on the public store.'))return;try{await api(`/api/store/admin/products/${id}`,{method:'DELETE'});await load();window.showStatus&&window.showStatus('Book archived.');}catch(e){window.showStatus&&window.showStatus(e.message,true);}}
  async function del(id){if(!confirm('Delete this book permanently? This cannot be undone.'))return;try{await api(`/api/store/admin/products/${id}?permanent=1`,{method:'DELETE'});await load();window.showStatus&&window.showStatus('Book deleted.');}catch(e){window.showStatus&&window.showStatus(e.message,true);}}
  async function deleteImage(id){if(!confirm('Remove this photo?'))return;try{await api(`/api/store/admin/product-images/${id}`,{method:'DELETE'});if(editingId)await edit(editingId);window.showStatus&&window.showStatus('Photo removed.');}catch(e){window.showStatus&&window.showStatus(e.message,true);}}
  function view(slug){window.open('/store/book/'+encodeURIComponent(slug),'_blank','noopener');}
  window.initStoreAdmin=mount;
  window.loadStoreAdmin=load;
  window.clearStoreForm=clearForm;
  window.saveStoreProduct=save;
  window.editStoreProduct=edit;
  window.archiveStoreProduct=archive;
  window.deleteStoreProduct=del;
  window.deleteStoreImage=deleteImage;
  window.viewStoreProduct=view;
})();
