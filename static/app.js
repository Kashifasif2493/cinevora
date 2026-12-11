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
