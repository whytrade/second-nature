// Before anything paints: the app's own screens take the colour the window has (the
// workspace's own, last time it showed), so nothing flashes another colour between the
// window, this screen and the workspace. With none yet they follow the system's light or
// dark. Also: which system this is, for its scroll bars.
(function () {
  var root = document.documentElement
  var app = window.desktopApp || {}
  var m = /(?:^#|&)bar=([0-9a-f]{6})(?:&|$)/i.exec(location.hash)
  var bar = m ? '#' + m[1] : (app.tone && app.tone.bar) || ''
  if (/^#[0-9a-f]{6}$/i.test(bar)) {
    var lin = function (i) {
      var c = parseInt(bar.substr(i, 2), 16) / 255
      return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)
    }
    var dark = 0.2126 * lin(1) + 0.7152 * lin(3) + 0.0722 * lin(5) < 0.179
    root.dataset.theme = dark ? 'dark' : 'light'
    root.style.setProperty('--bg', bar)
  }
  if (/win/i.test(navigator.platform || navigator.userAgent)) root.classList.add('os-windows')
})()
