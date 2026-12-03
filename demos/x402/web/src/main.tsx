import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { httpBackend } from './api/client';
import type { Backend } from './api/types';
import './styles/tokens.css';
import './styles/app.css';

async function chooseBackend(): Promise<Backend> {
  // Development only: `?mock=1` runs the page on fixtures, with no service.
  // The branch and the fixtures are removed from the production build.
  if (import.meta.env.DEV) {
    const query = new URLSearchParams(window.location.search);
    if (query.get('mock') === '1') {
      const { createMockBackend } = await import('./api/mock');
      return createMockBackend(query.get('case'));
    }
  }
  return httpBackend;
}

const root = document.getElementById('root');
if (root === null) throw new Error('The page is missing its root element.');

void chooseBackend().then((backend) => {
  createRoot(root).render(
    <StrictMode>
      <App backend={backend} />
    </StrictMode>,
  );
});
