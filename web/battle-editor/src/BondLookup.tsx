import {useMemo,useState} from 'react';
import {Search} from 'lucide-react';
import {Avatar} from './Avatar';
import {Modal} from './EditorModal';
import {filterCatalog,type Catalog,type Servant} from './model';
import {bondScopes,eligibleForms} from './bondLookupModel';
import './bondLookup.css';

export function BondLookup({catalog,onClose}:{catalog:Catalog;onClose:()=>void}) {
 const [selection,select] = useState(0);
 const [query,search] = useState('');
 const [classKey,chooseClass] = useState('');
 const [owned,setOwned] = useState(false);
 const inventory = !!catalog.inventory?.servants?.length;
 const classes = new Map(catalog.servants.map(s=>[s.classKey,s.className]));
 const groups = useMemo(()=>{
  const servants = filterCatalog('servant',catalog,{query,classKey,owned:inventory&&owned}) as Servant[];
  return bondScopes.map(([,,,target])=>servants.flatMap(servant=>{
   const forms = eligibleForms(servant.bond,target);
   return forms ? [{servant,forms}] : [];
  }));
 },[catalog,query,classKey,inventory,owned]);
 const [,name,scope,target] = bondScopes[selection];
 const results = groups[selection];
 const filtered = !!(query||classKey||inventory&&owned);
 return <Modal title="羁绊速查" wide onClose={onClose}>
  <div className="bond-lookup">
   <div className="lookup-tools">
    <label className="search-field"><Search size={16}/><input type="search" value={query} onChange={e=>search(e.target.value)} aria-label="搜索从者" placeholder="从者名 / 昵称 / 图鉴编号"/></label>
    <select aria-label="筛选职阶" value={classKey} onChange={e=>chooseClass(e.target.value)}>
     <option value="">全部职阶</option>
     {[...classes].map(([key,label])=>key&&<option key={key} value={key}>{label||key}</option>)}
    </select>
    {inventory&&<label><input type="checkbox" checked={owned} onChange={e=>setOwned(e.target.checked)}/> 仅已拥有</label>}
    <button className="text-button" disabled={!filtered} onClick={()=>{search('');chooseClass('');setOwned(false);}}>清除筛选</button>
   </div>
   <div className="lookup-list" role="group" aria-label="限定羁绊加成礼装">
    {bondScopes.map(([id,title,condition],i)=><button key={id} aria-pressed={selection===i} onClick={()=>select(i)}>
     <Avatar item={catalog.equips.find(e=>e.id===id)??{name:title}}/>
     <span><strong>{title}</strong><small>{condition}</small></span>
     <b>{groups[i].length}</b>
    </button>)}
   </div>
   <section className="lookup-results">
    <div className="lookup-summary" aria-live="polite">
     <strong>{name} · {scope}</strong><b>{results.length} 骑</b>
     <small>{target==='fsn'?'系列 7 张均为羁绊 +10%':'羁绊 +4% · 满破 +20%'}　{results.some(r=>r.forms.length>0)&&'金色标注为生效所需形态'}</small>
    </div>
    <div className="lookup-grid" key={JSON.stringify([selection,query,classKey,owned])}>
     {results.map(({servant:s,forms})=><article key={s.id}>
      <Avatar item={s}/>
      <div><small>{s.className} · ★{s.rarity} · No.{s.collectionNo??'—'}</small>
       <strong>{s.name}</strong>{forms.length>0&&<em>{forms.join(' / ')}</em>}</div>
     </article>)}
     {!results.length&&<p>{filtered?'这张礼装没有符合筛选的从者。可按其他礼装旁的人数切换，或清除筛选。':'暂无匹配的从者资料。'}</p>}
    </div>
   </section>
  </div>
 </Modal>;
}
