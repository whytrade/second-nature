import { useRef, useState, type ReactNode } from 'react'
import './kit.css'

/** A page: an optional title, then its sections. With `onFiles` the whole page is the place
 *  to drop files (no box to aim at); a Button with `onFiles` is the way without dragging.
 *  `onFiles` also gets the drop itself, read at once, for a page that walks dropped folders.
 *  `one`: a page whose whole job is one thing (a way in, a link that no longer works): a
 *  column as wide as its content, where the eye lands, its title read as the thing's name,
 *  its fields and its one button the column's full width. */
export function Page({ title, children, onFiles, dropLabel = 'Drop to add', testid, one }: {
  title?: ReactNode; children: ReactNode; onFiles?: (files: File[], drop?: DataTransfer) => void; dropLabel?: string; testid?: string; one?: boolean
}) {
  const [over, setOver] = useState(false)
  const depth = useRef(0)
  const carries = (e: React.DragEvent) => [...e.dataTransfer.types].includes('Files')
  const drop = onFiles ? {
    onDragEnter: (e: React.DragEvent) => { if (!carries(e)) return; depth.current += 1; setOver(true) },
    onDragLeave: () => { depth.current = Math.max(0, depth.current - 1); if (!depth.current) setOver(false) },
    onDragOver: (e: React.DragEvent) => { if (carries(e)) e.preventDefault() },
    onDrop: (e: React.DragEvent) => {
      if (!carries(e)) return
      e.preventDefault(); depth.current = 0; setOver(false)
      const files = [...e.dataTransfer.files]
      if (files.length) onFiles(files, e.dataTransfer)
    },
  } : {}
  return (
    <div className="k-page" data-one={one || undefined} data-drop={over ? dropLabel : undefined} data-testid={testid} {...drop}>
      {title && <h1 className="k-title">{title}</h1>}
      {children}
    </div>
  )
}
