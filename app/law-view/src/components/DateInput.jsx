import {useState} from 'react';
import {Icon} from './ui.jsx';
import {displayDate,inputDate,validDate} from '../lib/date-input.js';
import './date-input.css';

// 界面使用斜杠，表单和原生日期选择器继续使用 ISO 日期。
export function DateInput({value='',onChange,...props}){
  const [draft,setDraft]=useState(null);
  function typeDate(event){
    const text=event.target.value;
    const iso=inputDate(text);
    const valid=validDate(iso);
    setDraft(valid||!text?null:text);
    onChange(valid?iso:'');
  }
  return <span className="date-input">
    <input {...props} type="text" placeholder="yyyy/mm/dd" maxLength={10} autoComplete="off"
      value={draft??displayDate(value)} aria-invalid={draft!==null||undefined}
      onChange={typeDate} onBlur={()=>setDraft(null)}/>
    <span className="date-input-picker">
      <Icon name="calendar" size={17}/>
      <input type="date" aria-label="选择日期" value={value||''}
        onClick={event=>event.currentTarget.showPicker?.()}
        onChange={event=>{setDraft(null);onChange(event.target.value);}}/>
    </span>
  </span>;
}
