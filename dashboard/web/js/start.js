/* Start the app (loaded last, after every page). */
"use strict";

// ------------------------------------------------------------------------------------------------ start
buildNav();
window.addEventListener("hashchange", go);
document.addEventListener("visibilitychange", () => { if (!document.hidden) kick(); });
go();
pollLive();
LIVE_TIMER = setInterval(pollLive, 1500);
