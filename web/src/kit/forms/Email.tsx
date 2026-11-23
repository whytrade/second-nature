export type EmailForm = { kind: 'email'; to: string[]; cc?: string[]; subject: string; body: string }

/** A message as it will be read: who it goes to, its subject, its words. Nothing else. */
export function Email({ to, cc, subject, body }: EmailForm) {
  return (
    <article className="k-mail" data-testid="result-email">
      {(to.length > 0 || (cc?.length ?? 0) > 0) && (
        <dl className="k-details">
          {to.length > 0 && <><dt>To</dt><dd>{to.join(', ')}</dd></>}
          {!!cc?.length && <><dt>Cc</dt><dd>{cc.join(', ')}</dd></>}
        </dl>
      )}
      <h3>{subject}</h3>
      {body.split(/\n{2,}/).map((p, i) => <p key={i}>{p}</p>)}
    </article>
  )
}
