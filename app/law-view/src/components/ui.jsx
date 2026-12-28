import { Dialog, DropdownMenu, Tabs } from 'radix-ui';

const paths={
  trash:'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 10v7m4-7v7',
  calendar:'M4 5h16v16H4zM8 3v4m8-4v4M4 10h16M8 14h2m4 0h2m-8 3h2',
  layers:'M12 3 3 8l9 5 9-5-9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5',
  folder:'M3 6h7l2 2h9v12H3z',arrow:'M4 12h15m-6-6 6 6-6 6',back:'M20 12H5m6-6-6 6 6 6',clock:'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 4v5l3 2',warning:'M12 3 2 21h20L12 3Zm0 7v4m0 3h.01',
  refresh:'M20 7v5h-5M20 12a8 8 0 1 0-2.35 5.66',
  scale:'M12 3v17M7 20h10M3 7l9-3 9 3M6 6 3 13h6L6 6Zm12 0-3 7h6l-3-7ZM3 13c0 3 6 3 6 0m6 0c0 3 6 3 6 0',
  file:'M6 3h8l4 4v14H6zM14 3v5h4M9 12h6M9 16h6', book:'M3 5q5-2 9 1 4-3 9-1v14q-5-2-9 1-4-3-9-1zM12 6v14',
  court:'M3 9h18L12 3zm2 1v9m5-9v9m4-9v9m5-9v9M3 21h18',check:'M5 12l4 4L19 6',pass:'M20 12a8 8 0 1 1-3-6M8 12l3 3 7-8',issue:'M12 4a8 8 0 1 0 .01 16A8 8 0 0 0 12 4m0 4v5m0 3h.01',pending:'M12 4a8 8 0 1 0 .01 16A8 8 0 0 0 12 4',
  right:'m9 18 6-6-6-6',left:'m15 18-6-6 6-6',down:'m6 9 6 6 6-6',close:'m6 6 12 12M18 6 6 18',plus:'M12 4v16M4 12h16',minus:'M4 12h16',search:'M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13Zm5 12 5 5',
  user:'M12 3a4 4 0 1 0 .01 8A4 4 0 0 0 12 3m-7 18v-2a7 7 0 0 1 14 0v2',archive:'M4 5h16v4H4zM6 9v12h12V9m-9 4h6',download:'M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4',upload:'M12 16V4m-5 5 5-5 5 5M4 17v4h16v-4',clipboard:'M8 5H5v16h14V5h-3M8 3h8v4H8zM8 11h8M8 15h8',shield:'M12 3 4 6v5c0 5 3 8 8 10 5-2 8-5 8-10V6zM8 12l3 3 5-5',menu:'M4 6h16M4 12h16M4 18h16',edit:'m5 16 11-11 3 3-11 11-4 1zm9-9 3 3',eye:'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12m10-3a3 3 0 1 0 .01 6A3 3 0 0 0 12 9'
};

export function Icon({name,size=17,className=''}){return <svg className={'icon '+className} aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]||paths.file}/></svg>;}

export function FileBadge({name='',kind=''}){
  const extension=String(name||'').match(/\.([a-z0-9]{1,5})$/i)?.[1].toLowerCase()||String(kind||'').toLowerCase();
  const type=['pdf','doc','docx','xls','xlsx','csv','txt','md','png','jpg','jpeg','webp','tif','tiff'].includes(extension)?extension:'';
  const tone=type==='pdf'?'pdf':['xls','xlsx','csv'].includes(type)?'sheet':['png','jpg','jpeg','webp','tif','tiff'].includes(type)?'image':'document';
  return <span className={'file-badge file-icon '+tone} aria-hidden="true">{type?type.toUpperCase():<Icon name="file" size={18}/>}</span>;
}

export function BrandWordmark({dark=false,width=119,className=''}){
  const asset=`lawverify-wordmark${dark?'-on-dark':''}.svg`;
  return <img className={`lawverify-wordmark ${className}`} src={`${import.meta.env.BASE_URL}brand/${asset}`} alt="LawVerify" width={width} height={Math.round(width*137/478)}/>;
}

export function Button({primary=false,icon,children,className='',...props}){
  return <button className={`btn ${primary?'primary':''} ${className}`} type="button" {...props}>{icon&&<Icon name={icon}/>} {children}</button>;
}

export function Status({status,label}){
  const text=label||({pass:'已通过',retained:'已确认保留',pending:'待核验',review:'待复核',missing:'待补证',waiting:'等候材料',flagged:'存疑'}[status]||status);
  return <span className={'status '+status}><Icon name={status==='pass'?'pass':status==='pending'?'pending':'issue'} size={15}/>{text}</span>;
}

export function Modal({open,onClose,title,children,className='',descriptionId,closeText}){
  return <Dialog.Root open={open} onOpenChange={value=>{if(!value)onClose();}}>
    <Dialog.Portal><Dialog.Overlay className="modal-overlay"/><Dialog.Content className={'modal '+className} aria-describedby={descriptionId}>
      <header><Dialog.Title>{title}</Dialog.Title><Dialog.Close asChild>{closeText?<button type="button" className="btn modal-return" aria-label="关闭"><Icon name="left"/>{closeText}</button>:<button type="button" className="icon-btn" aria-label="关闭"><Icon name="close"/></button>}</Dialog.Close></header>
      {children}
    </Dialog.Content></Dialog.Portal>
  </Dialog.Root>;
}

export { DropdownMenu, Tabs };
