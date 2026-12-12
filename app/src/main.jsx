import { hasFiles } from './features/file-selection/dropped-files.mjs';
import { createRoot } from 'react-dom/client';
import { App } from './App.jsx';
import { AccountGate } from './features/auth/AccountGate.jsx';
import { desktopInvoke } from './features/auth/account-api.mjs';
import './prototype.css';
import './workbench.css';

const accountsEnabled = desktopInvoke() || import.meta.env.VITE_LAWVERIFY_ACCOUNT_DEV === '1';
createRoot(document.getElementById('root')).render(accountsEnabled
  ? <AccountGate>{account => <App account={account} />}</AccountGate>
  : <App />);

for (const eventName of ['dragover', 'drop']) {
  window.addEventListener(eventName, event => {
    if (hasFiles(event.dataTransfer)) event.preventDefault();
  });
}
