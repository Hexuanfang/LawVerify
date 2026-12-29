import {useId, useState} from 'react';
import {Button} from '../components/ui.jsx';
import {closedDateList, maxClosedDates} from '../lib/appeal.js';
import {displayDate,inputDate,validDate} from '../lib/date-input.js';
import './holiday-dates.css';

const weekdays=['一','二','三','四','五','六','日'];
const inRange=(date,from,until)=>(!from||date>=from)&&(!until||date<=until);

function MonthCalendar({month,setMonth,from,until,dates,onChange}){
  const first=new Date(month+'-01T00:00:00Z');
  const offset=(first.getUTCDay()+6)%7;
  const last=new Date(first);
  last.setUTCMonth(last.getUTCMonth()+1,0);
  const selected=new Set(dates);
  function move(step){
    const next=new Date(first);
    next.setUTCMonth(next.getUTCMonth()+step);
    setMonth(next.toISOString().slice(0,7));
  }
  function toggle(date){
    if(selected.has(date))selected.delete(date);
    else selected.add(date);
    onChange([...selected].sort().join('\n'));
  }
  return <div className="holiday-calendar" role="group" aria-label="休假日期多选日历">
    <div className="holiday-month">
      <Button icon="left" aria-label="上个月" disabled={month==='0000-01'||month<=from?.slice(0,7)} onClick={()=>move(-1)}/>
      <strong aria-live="polite">{first.getUTCFullYear()} 年 {first.getUTCMonth()+1} 月</strong>
      <Button icon="right" aria-label="下个月" disabled={month==='9999-12'||month>=until?.slice(0,7)} onClick={()=>move(1)}/>
    </div>
    <div className="holiday-days">
      {weekdays.map(day=><span key={day}>周{day}</span>)}
      {Array.from({length:last.getUTCDate()},(_,index)=>{
        const date=month+'-'+String(index+1).padStart(2,'0');
        const checked=selected.has(date);
        return <button key={date} type="button" aria-label={displayDate(date)} aria-pressed={checked}
          disabled={!checked&&(!inRange(date,from,until)||selected.size>=maxClosedDates)}
          style={index===0?{gridColumnStart:offset+1}:undefined} onClick={()=>toggle(date)}>{index+1}</button>;
      })}
    </div>
  </div>;
}

export function HolidayDates({value,from,until,disabled,onChange}){
  const id=useId();
  const [month,setMonth]=useState('');
  const dates=closedDateList(value);
  const valid=dates.filter(validDate);
  const today=new Date();
  const localDate=[today.getFullYear(),today.getMonth()+1,today.getDate()].map(n=>String(n).padStart(2,'0')).join('-');
  const initial=valid.find(date=>inRange(date,from,until))||
    (inRange(localDate,from,until)?localDate:validDate(from)?from:validDate(until)?until:localDate);
  const invalid=valid.length!==dates.length||valid.some(date=>!inRange(date,from,until));
  const open=Boolean(month)&&!disabled;
  const visibleMonth=inRange(month,from?.slice(0,7),until?.slice(0,7))?month:initial.slice(0,7);
  function typeDates(event){
    const text=inputDate(event.target.value);
    const added=closedDateList(text).find(date=>!dates.includes(date)&&validDate(date)&&inRange(date,from,until));
    if(added&&open)setMonth(added.slice(0,7));
    onChange(text);
  }
  return <div className="holiday-dates">
    <div className="holiday-label">
      <label htmlFor={id}>休假日期</label>
      <span aria-live="polite">已选 {valid.length} 天</span>
      <Button disabled={disabled} aria-expanded={open} aria-controls={id+'-calendar'}
        onClick={()=>setMonth(open?'':initial.slice(0,7))}>{open?'收起日历':'日历多选'}</Button>
    </div>
    <div id={id+'-calendar'} hidden={!open}>
      {open&&<MonthCalendar month={visibleMonth} setMonth={setMonth} from={from} until={until} dates={dates} onChange={onChange}/>}
    </div>
    <textarea id={id} rows={3} placeholder="逐行填写 yyyy/mm/dd" value={value.replaceAll('-','/')} disabled={disabled}
      onChange={typeDates}/>
    {invalid&&<small className="warn">请检查日期格式及日历起止范围。</small>}
    {dates.length>=maxClosedDates&&<small className="warn">最多选择 {maxClosedDates} 天。</small>}
  </div>;
}
