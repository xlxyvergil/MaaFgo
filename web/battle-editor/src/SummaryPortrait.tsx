import {useEffect,useState} from 'react';

export function SummaryPortrait({src,label,className='summary-portrait'}:{src?:string|null;label:string;className?:string}) {
 const [failed,setFailed]=useState(false);
 useEffect(()=>setFailed(false),[src]);
 return <span className={className} aria-hidden="true">
  {src&&!failed?<img src={src} alt="" loading="lazy" draggable={false} onError={()=>setFailed(true)}/>:<span>{label.slice(0,1)||'?'}</span>}
 </span>;
}
