import {useEffect,useState} from 'react';

export function Avatar({item,size='normal'}:{item?:{image?:string|null;name?:string;id?:number};size?:string}){const [failed,setFailed]=useState(false);useEffect(()=>setFailed(false),[item?.image]);return <div className={`avatar ${size}`} aria-label={item?.name}>{item?.image&&!failed?<img src={item.image} alt={item.name??''} loading="lazy" onError={()=>setFailed(true)}/>:<span>{item?.name?.slice(0,1)||'◇'}</span>}</div>;}
