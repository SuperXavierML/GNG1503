(() => {
  const timer = document.getElementById("measurement-countdown");
  if (!timer) {
    return;
  }

  const dueAt = Date.parse(timer.dataset.dueAt || "");
  if (Number.isNaN(dueAt)) {
    return;
  }

  const alertEnabled = timer.dataset.alertEnabled === "1";
  const banner = document.getElementById("due-alert-banner");
  let fiveMinuteAlertShown = false;
  let deadlineReachedLogged = false;

  console.info("[SPHM] measurement deadline timer initialized", {
    alertEnabled,
    dueAt: new Date(dueAt).toISOString(),
    delivery: "website_banner_and_patient_email",
  });

  const showFiveMinuteAlert = () => {
    if (!alertEnabled || fiveMinuteAlertShown) {
      return;
    }
    fiveMinuteAlertShown = true;
    console.info("[SPHM] five-minute measurement deadline website message shown");
    if (banner) {
      banner.textContent = timer.dataset.alertLabel;
      banner.classList.remove("d-none");
    }
  };

  const update = () => {
    const remaining = Math.max(0, dueAt - Date.now());
    if (remaining <= 5 * 60 * 1000 && remaining > 0) {
      showFiveMinuteAlert();
    }
    if (remaining === 0) {
      if (!deadlineReachedLogged) {
        deadlineReachedLogged = true;
        console.info("[SPHM] measurement deadline reached");
      }
      timer.textContent = timer.dataset.dueLabel;
      if (banner) {
        banner.classList.add("d-none");
      }
      return;
    }
    const totalSeconds = Math.floor(remaining / 1000);
    const days = Math.floor(totalSeconds / 86400);
    const hours = Math.floor((totalSeconds % 86400) / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;
    const clock = [hours, minutes, seconds]
      .map((value) => String(value).padStart(2, "0"))
      .join(":");
    timer.textContent = days > 0
      ? `${days} ${timer.dataset.daysLabel}, ${clock}`
      : clock;
  };

  update();
  window.setInterval(update, 1000);
})();
