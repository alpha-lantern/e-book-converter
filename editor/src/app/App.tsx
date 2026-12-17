import { Link, Route, Routes, type RouteObject } from 'react-router';
import { Editor } from '../screens/Editor';
import { ForgotPassword } from '../screens/ForgotPassword';
import { Library } from '../screens/Library';
import { SetPassword } from '../screens/SetPassword';
import { SignIn } from '../screens/SignIn';
import { SignUp } from '../screens/SignUp';
import { btn } from '../shared/ui';
import { RequireAuth } from './RequireAuth';
import { Shell } from './Shell';

/**
 * Data-router entry (createBrowserRouter in main.tsx, createMemoryRouter in
 * tests): one catch-all route that renders the declarative <AppRoutes>. A data
 * router is what makes useBlocker available, which the editor uses to hold
 * browser back/forward until its pending save is done.
 */
export const appRouteObjects: RouteObject[] = [{ path: '*', element: <AppRoutes /> }];

/** Routes. e2e/ relies on /books/:bookId. */
export function AppRoutes() {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route path="/sign-in" element={<SignIn />} />
        <Route path="/sign-up" element={<SignUp />} />
        <Route path="/forgot-password" element={<ForgotPassword />} />
        <Route path="/set-password" element={<SetPassword />} />
        <Route path="/" element={<RequireAuth><Library /></RequireAuth>} />
        <Route path="/books/:bookId" element={<RequireAuth><Editor /></RequireAuth>} />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}

function NotFound() {
  return (
    <div className="mx-auto max-w-xl px-4 py-12">
      <h1 className="text-2xl font-bold text-slate-900">Page not found</h1>
      <Link to="/" className={`${btn.primary} mt-6`}>
        Go to your books
      </Link>
    </div>
  );
}
