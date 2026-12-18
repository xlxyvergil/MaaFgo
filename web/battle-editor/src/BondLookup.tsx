import {useMemo,useState} from 'react';
import {Search} from 'lucide-react';
import {Avatar} from './Avatar';
import {Modal} from './EditorModal';
import {filterCatalog,type Catalog,type Servant} from './model';
import {bondScopes,combineForms,lookupHits} from './bondLookupModel';
import './commonTeams.css';
import './bondLookup.css';

export function BondLookup({catalog,onClose}:{catalog:Catalog;onClose:()=>void}) {
 const [selection,select] = useState<number[]>([]);
 const [mode,setMode] = useState<'all'|'any'>('all');
 const toggle = (i:number)=>select(prev=>prev.includes(i)?prev.filter(n=>n!==i):[...prev,i]);
 const [query,search] = useState('');
 const [classKey,chooseClass] = useState('');
 const [owned,setOwned] = useState(false);
 const inventory = !!catalog.inventory?.servants?.length;
 const classes = new Map(catalog.servants.map(s=>[s.classKey,s.className]));
 const rows = useMemo(()=>{
  const servants = filterCatalog('servant',catalog,{query,classKey,owned:inventory&&owned}) as Servant[];
  return servants.map(servant=>({servant,hits:lookupHits(servant.bond)}));
 },[catalog,query,classKey,inventory,owned]);
 const results = rows.flatMap(({servant,hits})=>{
  const forms=combineForms(selection.map(i=>hits[i]),mode);
  return forms ? [{servant,hits}] : [];
 });
 const filtered = !!(selection.length||query||classKey||inventory&&owned);
 return <Modal title="羁绊户口速查表" wide onClose={onClose}>
  <div className="bond-lookup">
   <div className="lookup-heading">
    <div className="common-teams-class-label">羁绊礼装 · 可多选<small>BOND BONUS</small></div>
    <div role="group" aria-label="礼装匹配方式">
     <button aria-pressed={mode==='all'} onClick={()=>setMode('all')}>全部满足</button>
     <button aria-pressed={mode==='any'} onClick={()=>setMode('any')}>满足任一</button>
    </div>
   </div>
   <div className="common-teams-classes lookup-list" role="group" aria-label="限定羁绊加成礼装">
    {bondScopes.map(([id,title,condition,target],i)=>{
     const active=selection.includes(i);
     return <button key={id} className={active?'selected':''} aria-pressed={active} onClick={()=>toggle(i)}
      title={title+' · '+condition+(target==='fsn'?' · 系列 7 张均为羁绊 +10%':' · 羁绊 +4% · 满破 +20%')}>
      <Avatar item={catalog.equips.find(e=>e.id===id)??{name:title}}/>
      <strong>{title}</strong>
      <span>{condition} · {rows.filter(row=>row.hits[i]!==null).length} 骑</span>
     </button>;
    })}
   </div>
   <div className="lookup-tools">
    <label className="search-field"><Search size={16}/><input type="search" value={query} onChange={e=>search(e.target.value)} aria-label="搜索从者" placeholder="从者名 / 昵称 / 图鉴编号"/></label>
    <select aria-label="筛选职阶" value={classKey} onChange={e=>chooseClass(e.target.value)}>
     <option value="">全部职阶</option>
     {[...classes].map(([key,label])=>key&&<option key={key} value={key}>{label||key}</option>)}
    </select>
    {inventory&&<label><input type="checkbox" checked={owned} onChange={e=>setOwned(e.target.checked)}/> 仅已拥有</label>}
    <button className="text-button" disabled={!filtered} onClick={()=>{select([]);search('');chooseClass('');setOwned(false);}}>清除筛选</button>
   </div>
   <section className="lookup-results">
    <div className="lookup-summary" aria-live="polite">
     <strong>{selection.length?'已选 '+selection.length+' 组礼装':'全部从者'} · {results.length} 骑</strong>
     <small>{selection.length===1?(bondScopes[selection[0]][3]==='fsn'?'系列 7 张均为羁绊 +10%':'羁绊 +4% · 满破 +20%'):'卡片数字为单组匹配人数'}</small>
     <small>蓝底为已选户口，金框表示有形态要求</small>
    </div>
    <div className="lookup-grid" key={JSON.stringify([selection,mode,query,classKey,owned])}>
     {results.map(({servant:s,hits})=><article key={s.id}>
      <Avatar item={s}/>
      <div><small>{s.className} · ★{s.rarity} · No.{s.collectionNo??'—'}</small>
       <strong>{s.name}</strong>
       <div className="lookup-tags" aria-label="适用羁绊户口">
        {hits.map((forms,i)=>{
         if(!forms)return null;
         const [id,title,condition]=bondScopes[i];
         return <span key={id} title={title} className={[(selection.includes(i)?'active':''),(forms.length?'conditional':'')].join(' ')}>
          {condition}{forms.length>0&&<em> · {forms.join(' / ')}</em>}
         </span>;
        })}
        {!hits.some(Boolean)&&<small>暂无匹配户口</small>}
       </div></div>
     </article>)}
     {!results.length&&<p>{filtered?'没有符合条件的从者，请调整礼装或清除筛选。':'暂无匹配的从者资料。'}</p>}
    </div>
   </section>
  </div>
 </Modal>;
}
