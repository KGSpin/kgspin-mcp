// The report view: draws one view from its data block (embedded, or from the render_view tool result over
// the MCP Apps host bridge). All data text is written with textContent.
(function(){
'use strict';
var NS=document.getElementById('ns').namespaceURI;
var LEGEND={'engine':'engine output (deterministic pipeline): solid','llm':'LLM pipeline output (a re-run can differ): dotted','assistant-proposed':'assistant-proposed, checked for location and schema: dashed'};
var GROUPING='Nodes group entities whose names match exactly (Unicode NFKC, case and spaces ignored) and whose type is the same, across documents: a name match, not entity resolution.';
var root=document.getElementById('app');
function el(tag,attrs,kids){var n=document.createElement(tag);for(var k in attrs||{}){if(k==='text')n.textContent=attrs[k];else if(k==='cls')n.className=attrs[k];else n.setAttribute(k,attrs[k]);}
 (kids||[]).forEach(function(c){if(c!==null&&c!==undefined)n.appendChild(typeof c==='string'?document.createTextNode(c):c);});return n;}
function sv(tag,attrs){var n=document.createElementNS(NS,tag);for(var k in attrs||{})n.setAttribute(k,attrs[k]);return n;}
function txt(s){return document.createTextNode(s===null||s===undefined?'':String(s));}
function hash(h){return h?el('code',{cls:'h',title:h,text:h.slice(0,12)}):txt('');}
function yn(v){return v===null||v===undefined?'not recorded':v===true?'yes':v===false?'no':String(v);}
function table(head,rows,cls){var t=el('table',{cls:cls||''});var tr=el('tr');head.forEach(function(h){tr.appendChild(el('th',{scope:'col',text:h}));});
 t.appendChild(el('thead',{},[tr]));var tb=el('tbody');rows.forEach(function(r){var row=el('tr');r.forEach(function(c){row.appendChild(el('td',{},[typeof c==='object'&&c!==null?c:txt(c)]));});tb.appendChild(row);});
 t.appendChild(tb);return t;}
// fine print: one plain line stays visible; the full exact text is one click away
function more(label,body){return el('details',{cls:'fine'},[el('summary',{text:label||'how this is computed'}),typeof body==='string'?el('p',{text:body}):body]);}
// a list that is a table when wide and stacked cards when narrow (CSS below 800 px): each row is
// {s,r,o,file,sentence,meta:[[label,value]...],uid}; a row with an edge selects it in the graph
function cards(rows,cls,meta){var head=['subject','relationship','object','file','sentence'].concat(meta);
 var t=el('table',{cls:'cards '+(cls||'')}),tr=el('tr');head.forEach(function(h){tr.appendChild(el('th',{scope:'col',text:h}));});t.appendChild(el('thead',{},[tr]));
 var tb=el('tbody');rows.forEach(function(r){var row=el('tr',{cls:r.uid?'pick':''});
  [['c-s',r.s],['c-r',r.r],['c-o',r.o],['c-f',r.file],['c-sent',r.sentence]].forEach(function(c){row.appendChild(el('td',{cls:c[0],'data-label':''},[typeof c[1]==='object'&&c[1]!==null?c[1]:txt(c[1])]));});
  (r.meta||[]).forEach(function(m){row.appendChild(el('td',{cls:'c-m','data-label':m[0]},[typeof m[1]==='object'&&m[1]!==null?m[1]:txt(m[1])]));});
  if(r.uid){row.tabIndex=0;row.setAttribute('role','button');row.title='show this edge in the graph';
   var go=function(){pick(r.uid);};row.addEventListener('click',go);row.addEventListener('keydown',function(k){if(k.key==='Enter'){k.preventDefault();go();}});}
  tb.appendChild(row);});t.appendChild(tb);return el('div',{cls:'scroll'},[t]);}
var UID={};
function pick(uid){var i=UID[uid];if(i===undefined||!graph.select)return;graph.select(i);var ev=document.getElementById('evidence');if(ev)ev.scrollIntoView({block:'nearest',behavior:'smooth'});}
function frag(parts){var f=document.createDocumentFragment();parts.forEach(function(p){f.appendChild(typeof p==='string'?txt(p):p);});return f;}
function base(p){return String(p||'').split('/').pop();}
function basis(f){var d=el('details',{},[el('summary',{text:'how this is known'})]);var ul=el('ul');Object.keys(f.basis||{}).sort().forEach(function(k){ul.appendChild(el('li',{},[el('b',{text:k}),': '+f.basis[k]]));});d.appendChild(ul);return d;}
function facts(f){if(f&&f.engine_process===false)return frag(['No engine process ran (the server checked the assistant\'s proposals).',el('br'),'LLM calls: the chat assistant\'s, made by the host, not counted here',basis(f)]);
 if(!f||!('engine_network' in f))return txt('not recorded (run made before the server recorded these facts)');
 return frag(['LLM calls: '+yn(f.llm_calls),el('br'),'API key used: '+yn(f.api_key_used),el('br'),'Engine network: '+f.engine_network,basis(f)]);}
var ENGINE_KEYS=['kgspin-core','kgspin-blueprint'];
function engine(e){if(!e)return txt('not recorded');var parts=ENGINE_KEYS.map(function(k){return k+' '+(e[k]||'not recorded');});
 parts.push('document type file '+(e.document_type_sha256?e.document_type_sha256.slice(0,12):'none'));
 (e.models||[]).forEach(function(m){parts.push(m.kind+' '+m.name+(m.revision?' @'+m.revision:''));});
 var f=document.createDocumentFragment();parts.forEach(function(p,i){if(i)f.appendChild(el('br'));f.appendChild(txt(p));});return f;}
function determinism(d){if(!d)return txt('not checked yet');
 return frag([el('strong',{text:d.identical?'IDENTICAL':'DIFFERENT'}),' (the determinism check\'s two repeat runs of this request)',el('br'),hash(d.run_1.run_content_sha256),' repeat 1',el('br'),hash(d.run_2.run_content_sha256),' repeat 2']);}

function draw(D,sha){
 root.textContent='';
 UID={};D.edges.forEach(function(e,i){UID[e.uid]=i;});
 var head=el('header',{},[el('h1',{text:'KGSpin extraction report'}),el('p',{cls:'sha'},['view_sha256 ',el('code',{text:sha||''})]),
  more('what this hash depends on','The sha256 of the data block, which depends only on: '+D.depends_on+'.')]);
 root.appendChild(head);
 if(D.assistant)root.appendChild(assistant(D.assistant));
 var strip=el('ul',{cls:'strip','aria-label':'summary'});D.summary.forEach(function(p){strip.appendChild(el('li',{},[el('span',{text:p[0]}),el('b',{text:p[1]})]));});
 root.appendChild(strip);
 root.appendChild(graph(D));
 if(D.side_by_side)root.appendChild(side(D));
 root.appendChild(key(D));
 if(D.proposals&&D.proposals.length)root.appendChild(proposals(D));
 root.appendChild(edgeTable(D));
 root.appendChild(ran(D));
}
function assistant(a){var s=el('section',{id:'assistant',cls:'assistant','aria-label':'written by the assistant'},[el('p',{cls:'tag',text:'Written by the assistant'})]);
 if(a.question)s.appendChild(el('p',{cls:'q free',text:a.question}));if(a.answer)s.appendChild(el('p',{cls:'free',text:a.answer}));
 if(a.citations.length){var ul=el('ul',{cls:'cites'});a.citations.forEach(function(c){ul.appendChild(el('li',{cls:c.status==='verified'?'ok':'bad'},[el('code',{text:c.id}),': '+c.status+(c.edges.length?' ('+c.edges.join(', ')+')':'')]));});
  var bad=a.citations.filter(function(c){return c.status!=='verified';}).length;
  s.appendChild(el('details',{},[el('summary',{text:'Cited edges: '+a.citations.length+(bad?', '+bad+' unverified':', all on this page')+' (checked by the server)'}),ul]));}
 return s;}

function graph(D){
 var L=D.layout,C=D.colours,E=D.edges,N={},st={leaves:L.leaves_shown,key:false,sel:-1};D.nodes.forEach(function(n){N[n.id]=n;});
 var sec=el('section',{id:'graph-section'},[el('h2',{text:'The graph'})]);
 var form=el('form',{cls:'controls'});form.addEventListener('submit',function(ev){ev.preventDefault();});
 var counts={};E.forEach(function(e){var k=e[C.line_field];counts[k]=(counts[k]||0)+1;});
 var r1=el('div',{cls:'row'},[el('span',{cls:'lab',text:C.line_field==='runset'?'produced by':'relationships'})]);
 Object.keys(C.line).forEach(function(k){var cb=el('input',{type:'checkbox',cls:'f-grp',value:k});cb.checked=true;
  r1.appendChild(el('label',{cls:'chip'},[cb,el('span',{cls:'sw',style:'background:'+C.line[k]}),k,' ',el('small',{text:String(counts[k]||0)})]));});
 var r2=el('div',{cls:'row'},[el('span',{cls:'lab',text:'kind'})]);
 Object.keys(D.counts.edges_by_kind).sort().forEach(function(k){var cb=el('input',{type:'checkbox',cls:'f-kind',value:k});cb.checked=true;
  var s=sv('svg',{width:'26',height:'8','aria-hidden':'true'});s.appendChild(sv('line',{'class':'k-'+k,x1:'0',y1:'4',x2:'26',y2:'4'}));
  r2.appendChild(el('label',{cls:'chip'},[cb,s,LEGEND[k]||k]));});
 var r3=el('div',{cls:'row'},[el('span',{cls:'lab',text:'entity types'})]);
 Object.keys(C.types).forEach(function(t){r3.appendChild(el('span',{cls:'chip'},[el('span',{cls:'dot',style:'background:'+C.types[t]}),t]));});
 var ent=el('input',{type:'search',id:'f-ent',autocomplete:'off',placeholder:'entity name contains...'});
 var r4=el('div',{cls:'row'},[el('label',{cls:'lab','for':'f-ent',text:'entity name'}),ent]),r5=el('div',{cls:'row'});
 var leafBox=null,keyBox=null;
 if(L.leaves){leafBox=el('input',{type:'checkbox',id:'f-leaf'});leafBox.checked=st.leaves;
  var what=Object.keys(L.leaf_types).map(function(k){return k+' '+L.leaf_types[k];}).join(', ');
  r5.appendChild(el('label',{cls:'chip'},[leafBox,'show leaf entities ',el('small',{text:'('+L.leaves+': '+what+'; each linked to one entity only)'})]));}
 if(D.key){keyBox=el('input',{type:'checkbox',id:'f-key'});r5.appendChild(el('label',{cls:'chip'},[keyBox,'mark answer-key results: ',el('span',{cls:'kdot fp'}),' false positive ',el('span',{cls:'kdot'}),' not in the key']));}
 var reset=el('button',{type:'button',id:'f-reset',text:'show all'});
 var shown=el('span',{id:'shown','aria-live':'polite'});
 r1.firstChild.className='lab short';r1.appendChild(el('span',{cls:'grow'}));r1.appendChild(shown);r1.appendChild(reset);
 var moreBox=el('details',{cls:'filters'},[el('summary',{text:'more filters'})]);[r2,r3,r4,r5].forEach(function(r){if(r.childNodes.length)moreBox.appendChild(r);});
 form.appendChild(r1);form.appendChild(moreBox);sec.appendChild(form);
 // the picture
 var svg=sv('svg',{id:'graph',role:'group','aria-label':'knowledge graph: '+D.counts.nodes+' nodes, '+D.counts.edges+' edges'});
 var defs=sv('defs'),mk={};Object.keys(C.line).forEach(function(k,i){var m=sv('marker',{id:'m'+i,viewBox:'0 0 10 10',refX:'9',refY:'5',markerWidth:'7',markerHeight:'7',orient:'auto-start-reverse'});
  m.appendChild(sv('path',{d:'M0 0L10 5L0 10z',fill:C.line[k]}));defs.appendChild(m);mk[k]='url(#m'+i+')';});svg.appendChild(defs);
 var ge=sv('g',{id:'edges'}),gn=sv('g',{id:'nodes'});svg.appendChild(ge);svg.appendChild(gn);
 var eg=E.map(function(e,i){var g=sv('g',{'class':'edge k-'+e.kind,'data-i':String(i),tabindex:'0',role:'button','aria-label':e.subject+' '+e.relationship+' '+e.object});
  var t=sv('title');t.textContent=e.subject+' -['+e.relationship+']-> '+e.object+' ('+e.kind+')';g.appendChild(t);
  var halo=sv('path',{'class':'halo'}),hit=sv('path',{'class':'hit'}),line=sv('path',{'class':'line',stroke:C.line[e[C.line_field]]});
  if(e.directed!==false)line.setAttribute('marker-end',mk[e[C.line_field]]);
  var lab=sv('text',{'class':'elabel'});lab.textContent=e.relationship;
  [halo,hit,line,lab].forEach(function(x){g.appendChild(x);});var badge=null;
  if(e.key_status==='not in the key'||e.key_status==='false positive'){var fp=e.key_status==='false positive';badge=sv('circle',{'class':'kbadge'+(fp?' fp':''),r:fp?'6':'5'});var bt=sv('title');bt.textContent=fp?'false positive: the answer key says the sentence does not assert this':'not in the answer key';badge.appendChild(bt);g.appendChild(badge);}
  g.addEventListener('click',function(){select(i);});g.addEventListener('keydown',function(k){if(k.key==='Enter'||k.key===' '){k.preventDefault();select(i);}});
  ge.appendChild(g);return {g:g,paths:[halo,hit,line],lab:lab,badge:badge};});
 var ng={};D.nodes.forEach(function(n){var g=sv('g',{'class':'node'+(n.leaf_of?' leaf':''),'data-id':n.id});var t=sv('title');
  t.textContent=n.name+' ('+(n.type||'no entity record')+'): '+n.members_total+' entity record(s) grouped by name; files: '+n.files.join(', ');g.appendChild(t);
  var c=C.types[n.type||'(no entity record)']||'#888';var box=sv('rect',{'class':'box',rx:'5',stroke:c}),bar=sv('rect',{width:'4',fill:c}),tx=sv('text');tx.textContent=n.name;
  [box,bar,tx].forEach(function(x){g.appendChild(x);});gn.appendChild(g);ng[n.id]={g:g,box:box,bar:bar,tx:tx};});
 var gw=el('div',{cls:'gwrap'}),canvas=el('div',{cls:'canvas'},[svg]);
 var ev=el('dl',{id:'ev'}),aside=el('aside',{id:'evidence','aria-live':'polite'},[el('h3',{text:'Evidence'}),el('p',{cls:'note',id:'ev-hint',text:'Click an edge in the picture, or a row in any list below, to see exactly what trace_edge returns for it.'}),ev]);
 gw.appendChild(canvas);gw.appendChild(aside);sec.appendChild(gw);
 sec.appendChild(el('p',{cls:'note',text:'Boxes are entities grouped by exact name (not entity resolution); arrows run from subject to object.'}));
 sec.appendChild(more('how this is computed',GROUPING+' Arrows run from subject to object; relationships the bundle declares undirected have no arrowhead. Layout: '+L.rule+'.'));
 function place(){
  // always drawn at full size, so names keep their size: the across placement when it fits the frame, else the
  // server's narrow top-to-bottom placement when it fits, else across with the frame scrolling sideways
  var w=canvas.clientWidth-2,across=st.leaves?L.size:L.size_compact,down=L.size_down?(st.leaves?L.size_down:L.size_down_compact):null;
  var dn=!!down&&w>0&&+across[0]>w&&+down[0]<=w,size=dn?down:across,sfx=(dn?'_down':'')+(st.leaves?'':'_compact');
  canvas.classList.toggle('down',dn);svg.setAttribute('viewBox','0 0 '+size[0]+' '+size[1]);
  svg.setAttribute('width',size[0]);svg.setAttribute('height',size[1]);
  D.nodes.forEach(function(n){var b=n['box'+sfx]||n[dn?'box_down':'box'],o=ng[n.id];
   o.box.setAttribute('x',b[0]);o.box.setAttribute('y',b[1]);o.box.setAttribute('width',b[2]);o.box.setAttribute('height',b[3]);
   o.bar.setAttribute('x',b[0]);o.bar.setAttribute('y',b[1]);o.bar.setAttribute('height',b[3]);
   o.tx.setAttribute('x',(+b[0]+9).toFixed(1));o.tx.setAttribute('y',(+b[1]+ +b[3]/2).toFixed(1));});
  E.forEach(function(e,i){var d=e['path'+sfx],m=e['mid'+sfx],o=eg[i];if(!d)return;
   o.paths.forEach(function(p){p.setAttribute('d',d);});o.lab.setAttribute('x',m[0]);o.lab.setAttribute('y',(+m[1]-8).toFixed(1));
   if(o.badge){o.badge.setAttribute('cx',m[0]);o.badge.setAttribute('cy',m[1]);}});}
 function apply(){var grp={},kinds={};form.querySelectorAll('input.f-grp').forEach(function(c){if(c.checked)grp[c.value]=1;});
  form.querySelectorAll('input.f-kind').forEach(function(c){if(c.checked)kinds[c.value]=1;});
  var q=ent.value.trim().toLowerCase(),n=0,used={},hidden=0;
  E.forEach(function(e,i){var ok=grp[e[C.line_field]]&&kinds[e.kind]&&(st.leaves||!e.to_leaf)&&(!q||N[e.source].name.toLowerCase().indexOf(q)>=0||N[e.target].name.toLowerCase().indexOf(q)>=0);
   if(ok){n++;used[e.source]=1;used[e.target]=1;}eg[i].g.classList.toggle('hide',!ok);var row=rows[i];if(row)row.classList.toggle('hide',!ok);});
  var all=n===E.length;D.nodes.forEach(function(nd){var g=ng[nd.id].g;g.classList.toggle('off',!!nd.leaf_of&&!st.leaves);
   g.classList.toggle('dim',!all&&!used[nd.id]&&!(q&&nd.name.toLowerCase().indexOf(q)>=0));});
  canvas.classList.toggle('showkey',st.key);
  shown.textContent='Showing '+n+' of '+E.length+' edges'+(all?'.':' (the rest are hidden by these controls, not dropped).');}
 function select(i){st.sel=i;eg.forEach(function(o,j){o.g.classList.toggle('sel',j===i);});
  D.nodes.forEach(function(n){ng[n.id].g.classList.toggle('hl',n.id===E[i].source||n.id===E[i].target);});
  rows.forEach(function(r,j){r.classList.toggle('sel',j===i);});
  var t=E[i].trace;ev.textContent='';document.getElementById('ev-hint').textContent=E[i].subject+' -['+E[i].relationship+']-> '+E[i].object;
  Object.keys(t).forEach(function(k){var v=t[k];var obj=v!==null&&typeof v==='object';ev.appendChild(el('dt',{text:k}));
   ev.appendChild(el('dd',{cls:obj?'mono':'',text:obj?JSON.stringify(v,null,1):String(v)}));});
  if(E[i].degraded){ev.appendChild(el('dt',{text:'document output'}));ev.appendChild(el('dd',{cls:'bad',text:E[i].degraded}));}
  if(E[i].key_status){ev.appendChild(el('dt',{text:'answer key (this page)'}));ev.appendChild(el('dd',{text:E[i].key_status}));}}
 var rows=[];graph.select=select;graph.rows=rows;graph.apply=apply;graph.place=place;
 if(window.ResizeObserver)new ResizeObserver(function(){place();}).observe(canvas);
 form.addEventListener('change',function(ev){if(ev.target===leafBox){st.leaves=leafBox.checked;place();}if(ev.target===keyBox)st.key=keyBox.checked;apply();});
 ent.addEventListener('input',apply);
 reset.addEventListener('click',function(){form.querySelectorAll('input[type=checkbox]').forEach(function(c){if(c!==keyBox)c.checked=true;});
  ent.value='';if(leafBox){st.leaves=true;place();}apply();});
 place();setTimeout(apply,0);return sec;}

function edgeTable(D){var box=el('details',{cls:'sec'},[el('summary',{},[el('h2',{text:'Every edge ('+D.edges.length+')'})])]),s=el('section',{id:'edges-section'},[box]);
 box.appendChild(el('p',{cls:'note',text:'The graph controls apply here too; a hidden edge is hidden, never dropped.'}));
 var head=['edge','subject','relationship','object','kind','file'].concat(D.side_by_side?['produced by']:[]).concat(D.key?['answer key']:[]);
 var t=table(head,[],'etable');t.id='etable';var tb=t.querySelector('tbody');
 D.edges.forEach(function(e,i){var b=el('button',{type:'button',cls:'open',text:e.edge_id});b.addEventListener('click',function(){graph.select(i);document.getElementById('evidence').scrollIntoView({block:'nearest',behavior:'smooth'});});
  var cells=[b,e.subject,e.relationship,e.object,e.kind+(e.degraded?' (degraded document)':''),base(e.source_file)].concat(D.side_by_side?[e.runset]:[]).concat(D.key?[e.key_status||'']:[]);
  var r=el('tr',{cls:'erow pick','data-i':String(i)});r.addEventListener('click',function(ev){if(ev.target!==b){graph.select(i);document.getElementById('evidence').scrollIntoView({block:'nearest',behavior:'smooth'});}});cells.forEach(function(c){r.appendChild(el('td',{},[typeof c==='object'?c:txt(c)]));});tb.appendChild(r);graph.rows.push(r);});
 box.appendChild(el('div',{cls:'scroll'},[t]));setTimeout(graph.apply,0);return s;}

function side(D){var sb=D.side_by_side,s=el('section',{id:'side'},[el('h2',{text:'Side by side'}),el('p',{cls:'note',text:'Rule: '+sb.rule+'.'})]);
 if(sb.documents){var lo=sb.documents.left_out||[];s.appendChild(el('p',{text:'Documents compared: '+sb.documents.compared.join(', ')+'. '+(lo.length?'Left out (not in every run): '+lo.map(function(x){return x.document+' ('+x.run_id+')';}).join(', ')+'.':'None left out.')}));}
 s.appendChild(el('p',{text:sb.facts_total+' facts; '+Object.keys(sb.facts_by_runs).map(function(k){return k+': '+sb.facts_by_runs[k];}).join('; ')+'.'}));
 s.appendChild(el('div',{cls:'scroll'},[table(['subject','relationship','object','file'].concat(sb.runs.map(function(r){return 'in '+r;})),
  sb.facts.map(function(f){return [f.subject,f.relationship,f.object,f.source_file].concat(f.present.map(function(ok){return el('span',{cls:ok?'ok':'bad',text:ok?'yes':'no'});}));}))]));
 s.querySelectorAll('tbody tr').forEach(function(tr,j){var f=sb.facts[j],hit=D.edges.filter(function(e){return e.subject===f.subject&&e.relationship===f.relationship&&e.object===f.object&&base(e.source_file)===base(f.source_file);})[0];
  if(hit){tr.className='pick';tr.tabIndex=0;tr.title='show this edge in the graph';tr.addEventListener('click',function(){pick(hit.uid);});}});
 return s;}

var QUOTE_CHECKED_SHORT='Quote checked = the quote is in the document, names both, and the schema allows the pair of types. NOT checked: that the text states the relationship, its direction, negation, or the entity types.';
function proposals(D){var s=el('section',{id:'proposals'},[el('h2',{text:'Proposed by the assistant, checked by the server'}),el('p',{cls:'note',text:QUOTE_CHECKED_SHORT}),more('what "quote checked" means, exactly',D.quote_checked_means)]);
 if(D.definitions){var dl=el('dl');Object.keys(D.definitions).forEach(function(k){dl.appendChild(el('dt',{},[el('code',{text:k})]));dl.appendChild(el('dd',{text:D.definitions[k]}));});
  s.appendChild(more("the bundle's definitions",dl));}
 D.proposals.forEach(function(p){s.appendChild(el('h3',{text:base(p.document)+': '+p.quote_checked.length+' quote checked, '+p.refused.length+' refused'}));
  var rows=p.quote_checked.map(function(a){var uid=D.edges.filter(function(e){return e.edge_id===a.edge_id&&e.kind==='assistant-proposed';}).map(function(e){return e.uid;})[0];
    return {s:a.subject,r:a.relationship,o:a.object,file:'',sentence:a.sentence||'',uid:uid,meta:[['verdict',el('span',{cls:'ok',text:'quote checked'})],['reason',''],['edge',el('code',{text:a.edge_id||''})]]};})
   .concat(p.refused.map(function(r){var q=r.proposal||{};return {s:q.subject||'',r:q.relationship||q.predicate||'',o:q.object||'',file:'',sentence:q.quote||'',
    meta:[['verdict',el('span',{cls:'bad',text:'refused'})],['reason',frag([el('code',{text:r.reason||''}),' '+(r.why||'')])],['edge','']]};}));
  s.appendChild(cards(rows,'props',['verdict','reason','edge']));});
 return s;}

var OUTCOME_LABEL={found:'Found',missed:'Missed (false negatives)',false_positive:'False positives',correctly_refused:'Correctly refused'};
var OUTCOME_NOTE={found:'asserted in the key; an edge was produced',missed:'asserted in the key; no edge produced',false_positive:'the key says the sentence does not assert it; an edge was produced',correctly_refused:'the key says the sentence does not assert it; no edge produced'};
var OUTCOME_OPEN={missed:true,false_positive:true};
function tile(label,value,cls){return el('li',{cls:cls||''},[el('span',{text:label}),el('b',{text:value})]);}
function key(D){var k=D.key,s=el('section',{id:'key'},[el('h2',{text:'Against an answer key'})]);
 if(!k){s.appendChild(el('p',{text:D.key_error||'No answer key given (compare_to_key).'}));return s;}var c=k.counts;
 var board=el('ul',{cls:'strip score','aria-label':'answer key scoreboard'},[tile('Found',c.found+' of '+c.asserted,'ok'),tile('Missed',String(c.missed),c.missed?'warn':'')]);
 if(c.not_asserted){board.appendChild(tile('False positives',String(c.false_positive),c.false_positive?'bad':''));board.appendChild(tile('Refused correctly',c.correctly_refused+' of '+c.not_asserted,'ok'));}
 board.appendChild(tile('Not in key',String(c.not_in_key)));s.appendChild(board);
 s.appendChild(el('p',{cls:'note'},['Key file ',el('code',{text:base(k.key_file)}),', sha256 ',hash(k.key_sha256),'. Not in key means only that the key does not list the edge.']));
 s.appendChild(more('how a key entry is matched',k.rule+' '+k.not_in_key_note));
 if(D.key_by_run)s.appendChild(el('div',{cls:'scroll'},[table(['run','found','missed','false positives','correctly refused','not in key'],Object.keys(D.key_by_run).map(function(r){var x=D.key_by_run[r];
  return [r,x.found+' of '+x.asserted,String(x.missed),String(x.false_positive),x.correctly_refused+' of '+x.not_asserted,String(x.not_in_key)];}))]));
 ['false_positive','missed','found','correctly_refused'].forEach(function(o){var rows=k[o]||[];if(o!=='found'&&o!=='missed'&&!c.not_asserted)return;
  var d=el('details',{cls:'outcome o-'+o},[el('summary',{},[el('h3',{cls:'o-'+o,text:OUTCOME_LABEL[o]+' ('+rows.length+')'})])]);if(OUTCOME_OPEN[o]&&rows.length)d.open=true;
  d.appendChild(el('p',{cls:'note',text:OUTCOME_NOTE[o]+'.'}));s.appendChild(d);
  if(!rows.length)return;var na=o==='false_positive'||o==='correctly_refused',hit=o==='found'||o==='false_positive';
  d.appendChild(cards(rows.map(function(r){var f=r.fact;
   return {s:f.subject,r:f.relationship,o:f.object,file:f.source_file||'',sentence:f.sentence||((r.edge_sentences||[]).join(' / ')),uid:hit?r.matched[0]:null,
    meta:(na?[['reason',f.reason||'']]:[]).concat(hit?[['edges',r.matched.join(', ')]]:[])};}),'o-'+o,(na?['reason']:[]).concat(hit?['edges']:[])));});
 var d=el('details',{cls:'outcome'},[el('summary',{},[el('h3',{text:'Not in key ('+k.not_in_key.length+')'})])]);
 d.appendChild(cards(k.not_in_key.map(function(x){return {s:x.subject,r:x.relationship,o:x.object,file:base(x.source_file),sentence:'',uid:x.uid,meta:[['kind',x.kind]]};}),'nik',['kind']));s.appendChild(d);
 return s;}

function origin(p){if(!p)return txt('a local file');
 if(p.how==='converted')return frag([txt('converted from '+base(p.original_path)+' (sha256 '),hash(p.original_sha256),txt(') by '+p.converter.name+' '+p.converter.version)]);
 return txt(p.source_url?'text passed by the assistant; it reported the source '+p.source_url+' (recorded, never fetched)':'text passed by the assistant; no source given');}
function ran(D){var box=el('details',{cls:'sec'},[el('summary',{},[el('h2',{text:'Documents and what ran'})])]),s=el('section',{id:'run'},[box]);
 var degraded=D.documents.filter(function(x){return x.degraded;}).length;
 box.appendChild(el('p',{cls:'note',text:D.documents.length+' document(s), '+D.runs.length+' run(s)'+(degraded?'; '+degraded+' degraded document(s): output not reliable':'')+'.'}));
 var rows=D.runs.map(function(r){var c=r.counts||{nodes_by_type:{},edges_by_relationship:{}};
  return [el('span',{cls:'nw',text:r.run_id}),r.result_kind,r.pipeline,frag([r.bundle||'',el('br'),hash(r.bundle_sha256)]),r.document_type||'',el('span',{cls:'nw',text:r.created||''}),
   r.wall_s===null||r.wall_s===undefined?'not recorded':r.wall_s+' s',frag([Object.keys(c.nodes_by_type).map(function(k){return k+' '+c.nodes_by_type[k];}).join(', '),el('br'),Object.keys(c.edges_by_relationship).map(function(k){return k+' '+c.edges_by_relationship[k];}).join(', ')]),
   hash(r.run_content_sha256),facts(r.cost_and_network),determinism(r.determinism),r.kind==='assistant-proposed'?txt('no engine process'):engine(r.engine)];});
 box.appendChild(el('h3',{text:'Runs'}));
 box.appendChild(el('div',{cls:'scroll'},[table(['run','result kind','pipeline','bundle','document type','created','wall time','nodes / edges','content hash','cost and network','same result twice?','engine (recorded in the run)'],rows,'runs')]));
 var covers={};D.runs.forEach(function(r){if(r.determinism)covers[r.determinism.hash_covers]=1;});
 box.appendChild(el('p',{cls:'note',text:'Wall time is measured on this machine. Hashes show their first 12 characters; hover for the whole value (the data block holds it too).'+(Object.keys(covers).length?' The content hash covers '+Object.keys(covers).join('; ')+'.':'')}));
 box.appendChild(el('h3',{text:'Documents'}));
 box.appendChild(el('div',{cls:'scroll'},[table(['file','bytes','sha256','where it came from','run','output'],D.documents.map(function(x){return [base(x.path),x.bytes===null||x.bytes===undefined?'':String(x.bytes),hash(x.sha256),origin(x.provenance),el('span',{cls:'nw',text:x.run_id}),x.degraded?el('span',{cls:'bad',text:x.degraded}):'ok'];}))]));
 if(D.documents.some(function(x){return x.provenance&&x.provenance.how==='converted';}))box.appendChild(el('p',{cls:'note',text:'Converted documents: the server turned an HTML or PDF file into plain text on this machine; evidence offsets and sentences refer to that converted text, not to the original file.'}));
 var differ=D.runs.some(function(r){return r.kind!=='assistant-proposed'&&(!r.engine||ENGINE_KEYS.some(function(k){return r.engine[k]!==D.versions[k];}));});
 box.appendChild(el('p',{cls:'note',text:'kgspin-mcp '+D.versions['kgspin-mcp']+' made this page.'+(differ?' Installed when this page was made (differs from what a run recorded): '+ENGINE_KEYS.map(function(k){return k+' '+D.versions[k];}).join(', ')+'.':'')}));
 if(degraded)box.open=true;
 return s;}

function status(t){root.textContent='';root.appendChild(el('p',{id:'status',text:t}));}

// ---------------------------------------------------------------- data: embedded (standalone file) or over the host bridge (MCP App)
var embedded=document.getElementById('kgspin-data');
if(embedded){draw(JSON.parse(embedded.textContent),embedded.getAttribute('data-sha256'));return;}
status('Waiting for the report data from the kgspin server...');
var nextId=0,pending={},lastSize='',observing=false;
function post(m){window.parent.postMessage(m,'*');}
function request(method,params){nextId+=1;pending[nextId]=method;post({jsonrpc:'2.0',id:nextId,method:method,params:params});}
function hostContext(ctx){if(!ctx)return;if(ctx.theme)document.documentElement.setAttribute('data-theme',ctx.theme);
 var v=ctx.styles&&ctx.styles.variables;if(v)Object.keys(v).forEach(function(k){if(k.indexOf('--')===0&&typeof v[k]==='string')document.documentElement.style.setProperty(k,v[k]);});}
function result(r){r=r||{};var sc=r.structuredContent;
 if(r.isError||!sc||!sc.view){var t=(r.content||[]).filter(function(c){return c.type==='text';}).map(function(c){return c.text;}).join(' ');status('No report: '+(t||'the tool returned no view'));return;}
 draw(sc.view,sc.view_sha256);}
window.addEventListener('message',function(ev){if(ev.source!==window.parent)return;var m=ev.data;if(!m||m.jsonrpc!=='2.0')return;
 if(m.id!==undefined&&m.method===undefined){var meth=pending[m.id];delete pending[m.id];
  if(meth==='ui/initialize'){
   if(m.error){status('The host refused to start this view: '+(m.error.message||'ui/initialize failed')+'. Open the saved report file instead.');return;}
   hostContext((m.result||{}).hostContext);post({jsonrpc:'2.0',method:'ui/notifications/initialized',params:{}});
   // size reports start only after initialized (the host expects nothing from the view before it)
   if(!observing&&window.ResizeObserver){observing=true;new ResizeObserver(size).observe(document.body);}size();}
  return;}
 if(m.method==='ui/notifications/tool-result')result(m.params);
 else if(m.method==='ui/notifications/tool-input')status('Building the report...');
 else if(m.method==='ui/notifications/tool-cancelled')status('The report was cancelled: '+((m.params&&m.params.reason)||''));
 else if(m.method==='ui/notifications/host-context-changed')hostContext(m.params);
 else if(m.method==='ui/resource-teardown'&&m.id!==undefined)post({jsonrpc:'2.0',id:m.id,result:{}});
 else if(m.id!==undefined)post({jsonrpc:'2.0',id:m.id,error:{code:-32601,message:'method not supported by this view'}});});
function size(){var w=Math.ceil(document.documentElement.scrollWidth),h=Math.ceil(document.documentElement.scrollHeight),k=w+'x'+h;
 if(k!==lastSize){lastSize=k;post({jsonrpc:'2.0',method:'ui/notifications/size-changed',params:{width:w,height:h}});}}
request('ui/initialize',{appInfo:{name:'kgspin-report',version:document.getElementById('app').getAttribute('data-version')},appCapabilities:{},protocolVersion:document.getElementById('app').getAttribute('data-protocol')});
})();
