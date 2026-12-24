const OFFICE = ['engineer', 'manager', 'admin'];
const EDIT = ['engineer', 'admin'];

export const BUILTIN_ROLE_CODES = [...OFFICE, 'foreman'];

const roleLimits = {
  '/shop/my-day': ['foreman', 'admin'],
  '/dashboard': OFFICE, '/progress': OFFICE, '/headcount': OFFICE,
  '/daily-headcount': OFFICE, '/timesheet': OFFICE, '/concrete': OFFICE, '/rebar': OFFICE,
  '/reports-center': OFFICE, '/phase2': OFFICE,
  '/refs': EDIT, '/import': EDIT, '/users': ['admin'], '/audit': ['admin'],
};

export const normalizePagePath = (path) => path.toLowerCase().replace(/\/+$/, '');

export function canOpenPage(role, rules, path) {
  const normalized = normalizePagePath(path);
  const family = /^\/structure\/albums\/[^/]+(?:\/[^/]+)?$/.test(normalized) ? '/structure'
    : /^\/(reports|facts)\//.test(normalized) ? normalized.split('/').slice(0, 2).join('/') : normalized;
  if (family === '/profile') return true;
  if (family === '/rd') return EDIT.includes(role) && rules?.[family] !== 'closed';
  if (['menu', 'link'].includes(rules?.[family])) return true;
  return BUILTIN_ROLE_CODES.includes(role) && (!roleLimits[family] || roleLimits[family].includes(role))
    && rules?.[family] !== 'closed';
}

/** Present existing page rules as an access decision without changing them. */
export function rolePageAccess(role, path) {
  const mode = role.page_modes?.[path];
  if (mode === 'closed') return 'closed';
  if (mode === 'menu' || mode === 'link') return 'open';
  if (path.startsWith('custom:') || !role.builtin) return 'closed';
  return canOpenPage(role.code, {}, path) ? 'open' : 'closed';
}

export function canStartOn(role, path, published) {
  if (path === '/profile') return true;
  if (rolePageAccess(role, path) !== 'open') return false;
  const kinds = published?.[path];
  const staffing = role.permissions.includes('staffing.summary');
  const isStaffing = (kind) => kind.startsWith('staffing-');
  if (path.startsWith('custom:')) {
    return !!kinds?.length && (staffing || !kinds.some(isStaffing));
  }
  return !kinds || kinds.some((kind) => !isStaffing(kind) || staffing);
}
