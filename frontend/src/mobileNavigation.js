// Groups are already filtered according to the user's page access.
export function mobileNavigation(groups, { foreman, hasCustomPages }) {
  const items = (groups[0]?.items || []).slice(0, hasCustomPages ? 3 : 4);
  if (foreman && !items.some((item) => item.to === '/structure')) {
    const structure = groups.flatMap((group) => group.items).find((item) => item.to === '/structure');
    if (structure) items.push(structure);
  }
  return items;
}
