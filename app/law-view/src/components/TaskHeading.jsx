import {Icon} from './ui.jsx';

export function TaskHeading({title,status,tone,documentName,progress,children}){
  return <header className="task-heading">
    <div className="task-heading-row">
      <h1>{title}</h1>
      <span className={'status '+tone} role="status">{status}</span>
      {children&&<div className="task-heading-actions">{children}</div>}
    </div>
    <p><Icon name="file" size={15}/><span title={documentName}>{documentName}</span>
      {progress&&<strong>{progress}</strong>}
    </p>
  </header>;
}
