// The app's own screen: it finds the workspace and the window goes there. When the
// workspace does not answer it says so plainly and keeps trying by itself; when none is
// found it looks again on a press (an address can be entered as a last resort).
(function () {
  var screen = document.getElementById('screen')
  var title = document.getElementById('title')
  var line = document.getElementById('line')
  var found = document.getElementById('found')
  var again = document.getElementById('again')
  var other = document.getElementById('other')
  var typed = document.getElementById('typed')
  var address = document.getElementById('address')
  var timer = 0
  var busy = false

  function call(cmd, args) { return window.desktopApp.call(cmd, args) }
  // no web view menu on the app's own screens, and nothing on them to drag away
  document.addEventListener('contextmenu', function (e) { e.preventDefault() })
  document.addEventListener('dragstart', function (e) { e.preventDefault() })

  function show(state, h, p) {
    screen.dataset.state = state
    title.textContent = h || ''
    line.textContent = p || ''
    found.textContent = ''
    again.hidden = state !== 'away' && state !== 'none'
    again.textContent = state === 'none' ? 'Look again' : 'Try again'
    other.hidden = state !== 'none' || !typed.hidden
  }

  function answer(r) {
    window.clearTimeout(timer)
    if (r.state === 'open') { show('opening'); return }
    if (r.state === 'away') {
      show('away', 'Can’t reach your second-self', r.host + ' isn’t answering. Is that computer on?')
      timer = window.setTimeout(go, 5000) // keeps trying while this shows
      return
    }
    if (r.state === 'choose') {
      show('choose', 'Which one?', '')
      r.found.forEach(function (f) {
        var b = document.createElement('button')
        b.type = 'button'
        b.className = 'row'
        var n = document.createElement('b'); n.textContent = f.name || 'second-self'
        var h = document.createElement('span'); h.textContent = f.origin.replace(/^https?:\/\//, '')
        var o = document.createElement('i'); o.textContent = 'Open'
        b.append(n, h, o)
        b.addEventListener('click', function () { pick(f.origin) })
        found.append(b)
      })
      return
    }
    show('none', 'Can’t find your second-self', 'Nothing on this network answers yet. Is the computer that runs it on?')
  }

  function fail() { show('away', 'Can’t reach your second-self', ''); timer = window.setTimeout(go, 5000) }

  function go() {
    if (busy) return
    busy = true
    if (screen.dataset.state !== 'away') show('opening')
    call('connect').then(answer, fail).finally(function () { busy = false })
  }

  function pick(origin) {
    if (busy) return
    busy = true
    show('opening')
    call('look_again', { origin: origin }).then(answer, function () {
      typed.hidden = false
      show('none', 'Can’t open that address', 'Check it and try again.')
    }).finally(function () { busy = false })
  }

  again.addEventListener('click', function () { window.clearTimeout(timer); go() })
  other.addEventListener('click', function () { typed.hidden = false; other.hidden = true; address.focus() })
  typed.addEventListener('submit', function (e) {
    e.preventDefault()
    var v = address.value.trim()
    if (!v) return
    pick(/^https?:\/\//i.test(v) ? v : 'http://' + v)
  })

  if (/^#away(&|$)/.test(location.hash)) {
    show('away', 'Can’t reach your second-self', 'Trying again…')
    timer = window.setTimeout(go, 3000)
  } else {
    go()
  }
})()
