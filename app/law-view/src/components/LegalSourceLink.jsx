import {useState} from 'react';
import {nativeAvailable, openLegalSource} from '../lib/native.js';
import {sourceUrl} from '../lib/source-url.js';

export function LegalSourceLink({url}){
  const [error,setError]=useState('');
  const href=sourceUrl(url);
  if(!href)return url;
  async function open(event){
    if(!nativeAvailable())return;
    event.preventDefault();
    setError('');
    try{await openLegalSource(href);}
    catch(reason){setError(String(reason?.message||reason));}
  }
  return <><a href={href} target="_blank" rel="noopener noreferrer" onClick={open}
    style={{overflowWrap:'anywhere',textDecoration:'underline'}}>{url}</a>
    {error&&<span role="alert">{error}</span>}</>;
}

export function SourceDetails({row}){
  return row.details.map((line,index)=>{
    const link=row.sourceLinks?.[index];
    return <p key={index}>{link?<>{link.before}<LegalSourceLink url={link.url}/>{link.after}</>:line}</p>;
  });
}
