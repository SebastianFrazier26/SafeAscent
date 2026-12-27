import { Suspense, lazy } from 'react';
import App from './App';
import { pageForPath } from './routes';

// Lazy, so the draft text stays out of the map's bundle. The legal pages render outside App,
// so the first-visit notice never covers the terms it links to.
const LegalPage = lazy(() => import('./pages/LegalPage'));

export default function Root({ pathname = window.location.pathname }: { pathname?: string }) {
  const page = pageForPath(pathname);
  if (!page) return <App />;
  return (
    <Suspense fallback={null}>
      <LegalPage page={page} />
    </Suspense>
  );
}
