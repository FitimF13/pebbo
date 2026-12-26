import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { focusClickedControls } from './focus';
import './styles/tokens.css';
import './styles/base.css';
import './styles/robot.css';
import './styles/stage.css';
import './styles/control.css';

const root = document.getElementById('root');
if (!root) throw new Error('Missing #root element.');

focusClickedControls();
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
