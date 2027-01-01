// The intake page's Submit button stays at the end of the form until the
// person has scrolled to it once, and follows the foot of the window from
// then on. Following from the start, it could be pressed before the optional
// choices were seen, and one of those, sharing the letter with outside AI
// services, is ticked by default. After that first trip it follows them back
// up to a field they missed. Without this script it is an ordinary button.

const FOLLOWS = "fhi-submit-bar-follows";

export function setupSubmitBar(): void {
  const bar = document.getElementById("submit_bar");
  const button = document.getElementById("submit");
  if (bar === null || button === null) {
    return;
  }
  // The server sent the page back, so the form has been sent once already.
  if (document.querySelector(".fhi-form-errors") !== null) {
    bar.classList.add(FOLLOWS);
    return;
  }
  if (typeof IntersectionObserver === "undefined") {
    return;
  }
  const seen = new IntersectionObserver(
    (entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        bar.classList.add(FOLLOWS);
        seen.disconnect();
      }
    },
    { threshold: 1 },
  );
  seen.observe(button);
}
