// Click-to-load YouTube (fast page + privacy): iframe tab load hota hai jab user play dabaye.
document.addEventListener("click", function (e) {
  var b = e.target.closest(".yt button");
  if (!b) return;
  var box = b.parentElement, id = box.getAttribute("data-id");
  var f = document.createElement("iframe");
  f.src = "https://www.youtube-nocookie.com/embed/" + encodeURIComponent(id) + "?autoplay=1&rel=0";
  f.title = box.getAttribute("data-title") || "Video";
  f.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
  f.allowFullscreen = true;
  f.referrerPolicy = "strict-origin-when-cross-origin";
  box.innerHTML = ""; box.appendChild(f);
});

// Rail arrows (desktop): left/right buttons har horizontal row par
document.querySelectorAll(".rail-wrap").forEach(function (w) {
  var r = w.querySelector(".rail");
  [["prev", "\u2039", -1], ["next", "\u203A", 1]].forEach(function (d) {
    var b = document.createElement("button");
    b.type = "button"; b.className = "rail-btn " + d[0]; b.textContent = d[1];
    b.setAttribute("aria-label", d[0] === "prev" ? "Scroll left" : "Scroll right");
    b.addEventListener("click", function () { r.scrollBy({ left: d[2] * r.clientWidth * 0.85, behavior: "smooth" }); });
    w.appendChild(b);
  });
});

// Free movie player: apna <video> player; agar chal na sake to Archive ka player khud khul jata hai
document.querySelectorAll(".player[data-embed]").forEach(function (p) {
  function toEmbed() {
    if (p.querySelector("iframe")) return;
    var f = document.createElement("iframe");
    f.src = p.getAttribute("data-embed"); f.title = "Movie player"; f.allowFullscreen = true;
    p.innerHTML = ""; p.appendChild(f);
  }
  var v = p.querySelector("video");
  if (v) { var s = v.querySelector("source"); if (s) s.addEventListener("error", toEmbed); v.addEventListener("error", toEmbed); }
  var b = document.querySelector("[data-alt-player]"); if (b) b.addEventListener("click", toEmbed);
});

// YouTube (authorized full episodes/movies) - click par load, player frame ke andar
document.addEventListener("click", function (e) {
  var b = e.target.closest(".yt-fill button");
  if (!b) return;
  var box = b.parentElement, f = document.createElement("iframe");
  f.src = "https://www.youtube-nocookie.com/embed/" + encodeURIComponent(box.getAttribute("data-id")) + "?autoplay=1&rel=0&modestbranding=1";
  f.title = box.getAttribute("data-title") || "Video"; f.allowFullscreen = true;
  f.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen"; f.referrerPolicy = "strict-origin-when-cross-origin";
  f.style.cssText = "position:absolute;inset:0;width:100%;height:100%;border:0";
  box.innerHTML = ""; box.appendChild(f);
});
// Video.js player (MP4 / HLS / DASH) - error handling, quality menu
(function () {
  var el = document.getElementById("cv-player");
  if (!el) return;
  var wrap = el.closest(".player-wrap"), msg = wrap && wrap.querySelector(".player-msg");
  if (!window.videojs) { if (msg) msg.hidden = false; return; }
  var p = videojs(el, { fluid: false, fill: true, controls: true, preload: "metadata", playbackRates: [0.5, 0.75, 1, 1.25, 1.5, 2],
    controlBar: { pictureInPictureToggle: true }, vhs: { overrideNative: !videojs.browser.IS_ANY_SAFARI }, html5: { vhs: { overrideNative: !videojs.browser.IS_ANY_SAFARI }, nativeAudioTracks: !!videojs.browser.IS_ANY_SAFARI, nativeVideoTracks: !!videojs.browser.IS_ANY_SAFARI },
    userActions: { hotkeys: true } });
  if (el.getAttribute("data-src")) p.src({ src: el.getAttribute("data-src"), type: el.getAttribute("data-type") });   // HLS/DASH: VHS (MSE) se, taake quality levels milen
  p.on("error", function () {
    var emb = wrap && wrap.getAttribute("data-embed");
    if (emb) { var h = el.closest(".player"); var f = document.createElement("iframe"); f.src = emb; f.allowFullscreen = true; f.title = "Movie player";
      f.style.cssText = "position:absolute;inset:0;width:100%;height:100%;border:0"; p.dispose(); h.innerHTML = ""; h.appendChild(f); }
    else { if (msg) msg.hidden = false; }
  });
  p.on("loadedmetadata", function () {
    var ql = p.qualityLevels && p.qualityLevels(), tools = wrap && wrap.querySelector(".player-tools");
    if (!ql || !tools || ql.length < 2 || tools.querySelector("select")) return;
    var heights = []; for (var i = 0; i < ql.length; i++) if (ql[i].height && heights.indexOf(ql[i].height) < 0) heights.push(ql[i].height);
    if (heights.length < 2) return;
    heights.sort(function (a, b) { return b - a; });
    var s = document.createElement("select"); s.setAttribute("aria-label", "Quality");
    s.innerHTML = '<option value="auto">Auto quality</option>' + heights.map(function (h) { return '<option value="' + h + '">' + h + "p</option>"; }).join("");
    s.addEventListener("change", function () { for (var i = 0; i < ql.length; i++) ql[i].enabled = (s.value === "auto" || String(ql[i].height) === s.value); });
    tools.appendChild(s);
  });
})();
