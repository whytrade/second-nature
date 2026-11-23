import { NavLink } from 'react-router-dom'
import { Glass, GLASS_NAMES, type GlassName } from '../components/glass/Glass'
import { usePoll } from '../lib/poll'
import { views, type ViewRef } from './views'

/** The sidebar's hook for pack views: one link per view of an installed pack, drawn like
 *  the sidebar's other places. Nothing when no installed pack declares a view. */
export function PackLinks() {
  const { data } = usePoll<{ views: ViewRef[] }>('views', views.list, 60000)
  return (
    <>
      {(data?.views ?? []).map((v) => (
        <NavLink key={`${v.pack}/${v.key}`} to={`/v/${v.pack}/${v.key}`} className="nav-item" data-testid="nav-view">
          <Glass name={(GLASS_NAMES as string[]).includes(v.mark) ? (v.mark as GlassName) : 'cube'} tone="graphite" size={20} />
          <span className="grow">{v.name}</span>
        </NavLink>
      ))}
    </>
  )
}
