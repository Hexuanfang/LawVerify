import { createRoot } from 'react-dom/client';
import { App } from './App.jsx';
import { ModelPreparation } from './components/ModelPreparation.jsx';
import './style.css';
import './prototype-reference.css';
import './prototype-integration.css';
import './case-workspace.css';

createRoot(document.getElementById('root')).render(<ModelPreparation><App/></ModelPreparation>);
