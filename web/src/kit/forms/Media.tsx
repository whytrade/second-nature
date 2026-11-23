/** Pictures, large: one fills the width; several sit in a grid. */
export function Pictures({ urls }: { urls: string[] }) {
  return (
    <div className="k-pics" data-n={Math.min(urls.length, 3)} data-testid="result-images">
      {urls.map((u) => <img key={u} src={u} alt="" />)}
    </div>
  )
}

/** A video plays; a sound plays. */
export function Play({ url, sound }: { url: string; sound?: boolean }) {
  return sound
    ? <audio className="k-media" src={url} controls preload="metadata" data-testid="result-audio" />
    : <video className="k-media" src={url} controls preload="metadata" playsInline data-testid="result-video" />
}
