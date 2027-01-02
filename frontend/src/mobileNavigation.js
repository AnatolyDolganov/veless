// Groups are already filtered according to the user's page access.
// Bottom bar also always renders "Profile", and "More" when custom pages exist:
// 2 links (+ More) + Profile = 4 icons maximum on a phone screen.
export function mobileNavigation(groups, { foreman, hasCustomPages }) {
  const allItems = groups.flatMap((group) => group.items || []);
  const unique = [];
  const seen = new Set();
  for (const item of allItems) {
    if (!item?.to || seen.has(item.to)) continue;
    seen.add(item.to);
    unique.push(item);
  }
  const limit = hasCustomPages ? 2 : 3;
  if (!foreman) return unique.slice(0, limit);

  const byPath = new Map(unique.map((item) => [item.to, item]));
  const priority = ['/daily-report'];
  if (byPath.has('/shop/my-day')) priority.push('/shop/my-day');
  priority.push('/reports', '/facts', '/structure');

  const picked = [];
  const push = (item) => {
    if (item && picked.length < limit && !picked.some((x) => x.to === item.to)) picked.push(item);
  };
  priority.forEach((to) => push(byPath.get(to)));
  unique.forEach(push);
  return picked;
}
