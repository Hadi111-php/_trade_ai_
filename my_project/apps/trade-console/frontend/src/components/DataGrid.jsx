import { useMemo, useState } from 'react';

// جدول عمومی: مرتب‌سازی با کلیک روی هدر، جستجوی سراسری، فیلتر ستونی، و صفحه‌بندی.
export default function DataGrid({ columns, rows, pageSize = 25, emptyText = 'داده‌ای نیست', rowKey, onRowClick, activeKey }) {
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState({ key: null, dir: 1 });
  const [colFilters, setColFilters] = useState({});
  const [showFilters, setShowFilters] = useState(false);
  const [page, setPage] = useState(0);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return rows.filter((r) => {
      if (q && !columns.some((c) => String(r[c.key] ?? '').toLowerCase().includes(q))) return false;
      return columns.every((c) => {
        const f = (colFilters[c.key] || '').trim().toLowerCase();
        return !f || String(r[c.key] ?? '').toLowerCase().includes(f);
      });
    });
  }, [rows, columns, search, colFilters]);

  const sorted = useMemo(() => {
    if (!sort.key) return filtered;
    const col = columns.find((c) => c.key === sort.key);
    const num = col?.type === 'num';
    return [...filtered].sort((a, b) => {
      const x = a[sort.key], y = b[sort.key];
      if (x == null) return 1;
      if (y == null) return -1;
      if (num) return (Number(x) - Number(y)) * sort.dir;
      return String(x).localeCompare(String(y), 'en') * sort.dir;
    });
  }, [filtered, sort, columns]);

  const pages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const current = Math.min(page, pages - 1);
  const view = sorted.slice(current * pageSize, current * pageSize + pageSize);

  const toggleSort = (key) =>
    setSort((s) => (s.key === key ? { key, dir: -s.dir } : { key, dir: 1 }));

  return (
    <div className="grid-wrap">
      <div className="grid-toolbar">
        <input className="input grow" placeholder="جستجو در همه‌ی ستون‌ها…" value={search}
          onChange={(e) => { setSearch(e.target.value); setPage(0); }} />
        <button className="btn" onClick={() => setShowFilters((v) => !v)}>
          {showFilters ? 'بستن فیلترها' : 'فیلتر ستونی'}
        </button>
        <span className="muted">{sorted.length} از {rows.length} ردیف</span>
      </div>
      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c.key} onClick={() => toggleSort(c.key)} className={c.type === 'num' ? 'num' : ''}>
                  {c.label}
                  <span className="sort-ind">{sort.key === c.key ? (sort.dir === 1 ? ' ▲' : ' ▼') : ''}</span>
                </th>
              ))}
            </tr>
            {showFilters && (
              <tr className="filter-row">
                {columns.map((c) => (
                  <th key={c.key}>
                    <input className="input small" placeholder="فیلتر"
                      value={colFilters[c.key] || ''}
                      onChange={(e) => { setColFilters((f) => ({ ...f, [c.key]: e.target.value })); setPage(0); }} />
                  </th>
                ))}
              </tr>
            )}
          </thead>
          <tbody>
            {view.length === 0 && (
              <tr><td colSpan={columns.length} className="empty">{emptyText}</td></tr>
            )}
            {view.map((r, i) => {
              const k = rowKey ? rowKey(r) : i;
              return (
                <tr key={k} className={`${onRowClick ? 'clickable' : ''} ${activeKey === k ? 'active' : ''}`}
                  onClick={onRowClick ? () => onRowClick(r) : undefined}>
                  {columns.map((c) => (
                    <td key={c.key} className={c.type === 'num' ? 'num' : ''}>
                      {c.render ? c.render(r[c.key], r) : String(r[c.key] ?? '—')}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="pager">
          <button className="btn" disabled={current === 0} onClick={() => setPage(current - 1)}>قبلی</button>
          <span className="muted">صفحه {current + 1} از {pages}</span>
          <button className="btn" disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>بعدی</button>
        </div>
      )}
    </div>
  );
}
