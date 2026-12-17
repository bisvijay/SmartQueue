(() => {
  const isAppView = document.querySelector("#search-input") || document.querySelector(".dashboard-page");
  if (isAppView) {
    const url = new URL(window.location.href);
    if (url.searchParams.has("clientId")) {
      url.searchParams.delete("clientId");
      window.history.replaceState({}, "", url);
    }
  }

  const errorBanner = document.querySelector(".app-error");
  function showError(message) {
    errorBanner.textContent = message;
    errorBanner.hidden = !message;
  }

  async function api(path, options = {}) {
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
    const response = await fetch(path, {
      ...options,
      headers: { "content-type": "application/json", ...(csrfToken ? { "X-CSRF-Token": csrfToken } : {}), ...options.headers },
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || `Request failed (${response.status}).`);
    return body;
  }

  function navigate(view) {
    const destination = new URL(window.location.href);
    if (view === "customer") destination.searchParams.delete("view");
    else destination.searchParams.set("view", view);
    destination.searchParams.delete("clientId");
    window.location.assign(destination);
  }

  document.querySelectorAll("button[data-view]").forEach((button) => {
    button.addEventListener("click", () => navigate(button.dataset.view));
  });

  const searchInput = document.querySelector("#search-input");
  if (searchInput) {
    const locationInput = document.querySelector("#location-input");
    const locationLabel = document.querySelector("#location-label");
    const chips = [...document.querySelectorAll(".category-chip")];
    const cards = [...document.querySelectorAll(".provider-card")];
    const emptyState = document.querySelector("#empty-state");
    const count = document.querySelector("#result-count");
    let activeCategory = "All services";
    let favoritesOnly = false;
    let targetProviderId = new URL(window.location.href).searchParams.get("providerId");

    function filterProviders() {
      const query = searchInput.value.trim().toLowerCase();
      const locationQuery = locationInput.value.trim().split(",")[0].toLowerCase();
      let visible = 0;
      for (const card of cards) {
        const searchable = card.textContent.toLowerCase();
        const matches = (!targetProviderId || card.dataset.providerId === targetProviderId)
          && (favoritesOnly ? card.dataset.favorite === "true" : activeCategory === "All services" || card.dataset.category === activeCategory)
          && (!query || searchable.includes(query))
          && (!locationQuery || searchable.includes(locationQuery));
        card.hidden = !matches;
        if (matches) visible += 1;
      }
      count.textContent = visible;
      if (emptyState) emptyState.hidden = visible !== 0;
      locationLabel.textContent = locationInput.value || "all locations";
    }

    searchInput.addEventListener("input", filterProviders);
    locationInput.addEventListener("input", filterProviders);
    document.querySelector("#search-submit").addEventListener("click", () => {
      document.querySelector(".results-heading").scrollIntoView({ behavior: "smooth" });
      filterProviders();
    });
    document.querySelector("#all-nearby").addEventListener("click", () => {
      activeCategory = "All services";
      favoritesOnly = false;
      targetProviderId = null;
      chips.forEach((chip) => chip.classList.toggle("selected", chip.dataset.category === activeCategory));
      chips.forEach((chip) => chip.setAttribute("aria-pressed", String(chip.dataset.category === activeCategory)));
      filterProviders();
    });
    chips.forEach((chip) => chip.addEventListener("click", () => {
      activeCategory = chip.dataset.category;
      favoritesOnly = activeCategory === "Favorites";
      targetProviderId = null;
      chips.forEach((item) => item.classList.toggle("selected", item === chip));
      chips.forEach((item) => item.setAttribute("aria-pressed", String(item === chip)));
      filterProviders();
    }));
    document.querySelectorAll(".provider-card").forEach((card) => {
      card.dataset.favorite = card.dataset.favorite || "false";
    });
    document.querySelector("#clear-filters")?.addEventListener("click", () => {
      searchInput.value = "";
      activeCategory = "All services";
      favoritesOnly = false;
      targetProviderId = null;
      chips.forEach((chip) => chip.classList.toggle("selected", chip.dataset.category === activeCategory));
      chips.forEach((chip) => chip.setAttribute("aria-pressed", String(chip.dataset.category === activeCategory)));
      filterProviders();
    });
    filterProviders();

    async function joinQueue(button, services) {
      try {
        await api("/api/queues", {
          method: "POST",
          body: JSON.stringify({ providerId: button.dataset.providerId, ...(services ? { services } : {}) }),
        });
        window.location.reload();
      } catch (error) {
        showError(error.message);
      }
    }

    function openServicePicker(button, card, services) {
      document.querySelectorAll(".join-services-panel").forEach((panel) => panel.remove());
      document.querySelectorAll(".join-queue").forEach((item) => { item.hidden = false; });
      const panel = document.createElement("div");
      panel.className = "join-services-panel";
      const heading = document.createElement("p");
      heading.className = "join-services-heading";
      heading.textContent = "What service do you need?";
      panel.append(heading);
      const list = document.createElement("div");
      list.className = "join-services-list";
      const boxes = [];
      for (const service of services) {
        const label = document.createElement("label");
        label.className = "service-option";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.value = service.name;
        boxes.push(box);
        const text = document.createElement("span");
        text.textContent = service.name;
        label.append(box, text);
        if (service.minutes) {
          const minutes = document.createElement("span");
          minutes.className = "service-minutes";
          minutes.textContent = `${service.minutes} min`;
          label.append(minutes);
        }
        list.append(label);
      }
      panel.append(list);
      const note = document.createElement("p");
      note.className = "join-services-note";
      note.textContent = `You can pick more than one. Nothing picked? We’ll book “${services[0].name}”.`;
      panel.append(note);
      const actions = document.createElement("div");
      actions.className = "join-services-actions";
      const confirm = document.createElement("button");
      confirm.type = "button";
      confirm.className = "button button-dark";
      confirm.textContent = "Join queue";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "button button-outline";
      cancel.textContent = "Cancel";
      actions.append(confirm, cancel);
      panel.append(actions);
      confirm.addEventListener("click", async () => {
        confirm.disabled = true;
        await joinQueue(button, boxes.filter((box) => box.checked).map((box) => box.value));
      });
      cancel.addEventListener("click", () => {
        panel.remove();
        button.hidden = false;
      });
      button.hidden = true;
      card.querySelector(".card-footer").after(panel);
    }

    document.querySelectorAll(".join-queue").forEach((button) => button.addEventListener("click", () => {
      const card = button.closest(".provider-card");
      const services = card
        ? [...card.querySelectorAll(".service-tags span")]
            .map((tag) => ({ name: tag.textContent.trim(), minutes: Number(tag.dataset.minutes) || null }))
            .filter((service) => service.name)
        : [];
      if (button.classList.contains("button-joined") || services.length === 0) {
        // Already in line, or the provider lists no services: join directly —
        // the server books the default service.
        joinQueue(button);
        return;
      }
      openServicePicker(button, card, services);
    }));

    document.querySelectorAll(".leave-queue").forEach((button) => button.addEventListener("click", async () => {
      try {
        await api(`/api/queues/${encodeURIComponent(button.dataset.queueId)}`, {
          method: "DELETE",
        });
        window.location.reload();
      } catch (error) {
        showError(error.message);
      }
    }));

    document.querySelectorAll(".complete-service").forEach((button) => button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await api(`/api/queues/${encodeURIComponent(button.dataset.queueId)}/complete`, {
          method: "POST",
        });
        window.location.reload();
      } catch (error) {
        button.disabled = false;
        showError(error.message);
      }
    }));

    document.querySelectorAll(".favorite-button").forEach((button) => button.addEventListener("click", async () => {
      const adding = button.getAttribute("aria-pressed") !== "true";
      button.disabled = true;
      try {
        await api(`/api/favorites/${encodeURIComponent(button.dataset.providerId)}`, {
          method: adding ? "POST" : "DELETE",
        });
        button.setAttribute("aria-pressed", String(adding));
        button.classList.toggle("is-favorite", adding);
        button.setAttribute("aria-label", `${adding ? "Remove" : "Add"} ${button.dataset.providerName} ${adding ? "from" : "to"} favorites`);
        button.closest(".provider-card").dataset.favorite = String(adding);
        if (favoritesOnly) filterProviders();
      } catch (error) {
        showError(error.message);
      } finally {
        button.disabled = false;
      }
    }));

    const myQueueRefresh = document.querySelector("#refresh-my-queue");
  if (myQueueRefresh) {
    myQueueRefresh.addEventListener("click", () => window.location.reload());
  }

  if (document.querySelector("[data-customer-tab]")) {
    const selectCustomerTab = (name) => {
      document.querySelectorAll("[data-customer-tab]").forEach((button) => {
        const selected = button.dataset.customerTab === name;
        button.classList.toggle("is-selected", selected);
        button.setAttribute("aria-selected", String(selected));
      });
      document.querySelectorAll("[data-customer-panel]").forEach((panel) => {
        if (panel.dataset.customerPanel === name) {
          if (panel.id !== "empty-state") panel.hidden = false;
        } else {
          panel.hidden = true;
        }
      });
      if (name === "discover" && typeof filterProviders === "function") filterProviders();
    };
    document.querySelectorAll("[data-customer-tab]").forEach((button) => {
      button.addEventListener("click", () => selectCustomerTab(button.dataset.customerTab));
    });
    const myQueueFilterButtons = document.querySelectorAll("[data-my-queue-filter]");
    if (myQueueFilterButtons.length) {
      const selectMyQueueFilter = (name) => {
        myQueueFilterButtons.forEach((button) => {
          button.classList.toggle("is-selected", button.dataset.myQueueFilter === name);
        });
        document.querySelectorAll("[data-my-queue-bucket]").forEach((item) => {
          item.hidden = item.dataset.myQueueBucket !== name;
        });
        document.querySelectorAll("[data-my-queue-empty]").forEach((empty) => {
          const bucket = empty.dataset.myQueueEmpty;
          const hasItems = Boolean(document.querySelector(`[data-my-queue-bucket="${bucket}"]`));
          empty.hidden = bucket !== name || hasItems;
        });
      };
      myQueueFilterButtons.forEach((button) => {
        button.addEventListener("click", () => selectMyQueueFilter(button.dataset.myQueueFilter));
      });
    }
    document.querySelectorAll("[data-dismiss-review]").forEach((button) => {
      button.addEventListener("click", async () => {
        const panel = button.closest("[data-review-panel]");
        try {
          await api(`/api/queues/${encodeURIComponent(panel.dataset.visitId)}/dismiss-review`, { method: "POST" });
        } catch (error) {
          showError(error.message);
          return;
        }
        panel.remove();
        const remaining = document.querySelectorAll("[data-review-panel]").length;
        const badge = document.querySelector("[data-review-count]");
        if (badge) badge.textContent = remaining ? `(${remaining})` : "";
        if (!remaining) {
          const empty = document.querySelector("[data-reviews-empty]");
          if (empty) empty.hidden = false;
        }
      });
    });
  }

  document.querySelectorAll("[data-review-form]").forEach((form) => {
    const panel = form.closest("[data-review-panel]");
    const stars = [...form.querySelectorAll("[data-star]")];
    const notice = form.querySelector("[data-review-notice]");
    let rating = 0;
    const paintStars = () => {
      stars.forEach((star, index) => {
        star.textContent = index < rating ? "★" : "☆";
        star.classList.toggle("is-on", index < rating);
      });
    };
    stars.forEach((star) => {
      star.addEventListener("click", () => {
        rating = Number(star.dataset.star);
        paintStars();
      });
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!rating) {
        notice.hidden = false;
        notice.textContent = "Please pick a star rating first.";
        return;
      }
      try {
        await api(`/api/providers/${encodeURIComponent(panel.dataset.providerId)}/reviews`, {
          method: "POST",
          body: JSON.stringify({
            visitId: panel.dataset.visitId,
            rating,
            comment: form.querySelector(".review-comment").value.trim(),
          }),
        });
        const thanks = document.createElement("p");
        thanks.className = "review-done";
        thanks.textContent = `Thanks for your review! ${"★".repeat(rating)}${"☆".repeat(5 - rating)}`;
        form.replaceWith(thanks);
      } catch (error) {
        notice.hidden = false;
        notice.textContent = error.message;
      }
    });
  });

  const queuePanels = [...document.querySelectorAll("[data-queue-panel]")];
    if (queuePanels.length) {
      const refreshQueues = async () => {
        try {
          const current = await api("/api/queues/current");
          const queues = current.queues || [];
          if (queues.length !== queuePanels.length) {
            window.location.reload();
            return;
          }
          for (const panel of queuePanels) {
            const entry = queues.find((item) => item.id === panel.dataset.queueId);
            if (!entry || entry.status !== panel.dataset.queueStatus
              || String(Boolean(entry.buffer)) !== panel.dataset.queueBuffer) {
              window.location.reload();
              return;
            }
            panel.querySelector(".queue-position").textContent = entry.position;
            panel.querySelector(".queue-wait").textContent = entry.wait;
            const predicted = panel.querySelector(".queue-predicted");
            if (predicted && entry.predictedTurnAt) {
              predicted.textContent = new Date(entry.predictedTurnAt)
                .toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
                .replace(/^0/, "");
            }
          }
        } catch (error) {
          showError(error.message);
        }
      };
      window.setInterval(refreshQueues, 15000);
    }
  }

  const providerPage = document.querySelector(".dashboard-page[data-provider-id]");
  if (providerPage) {
    const providerId = providerPage.dataset.providerId;
    const queueRows = document.querySelector("#queue-rows");
    const queueCount = document.querySelector("#people-count");
    const callNextButton = document.querySelector("#call-next");
    const noWaiting = document.querySelector("#no-waiting");
    const queueFilters = document.querySelectorAll("[data-queue-filter]");
    const peopleMetric = document.querySelector("#provider-people-metric");
    const waitMetric = document.querySelector("#provider-wait-metric");
    const serviceDuration = Number(providerPage.dataset.serviceDuration) || 15;
    const staffCount = Number(providerPage.dataset.staffCount) || 1;
    // Share the queue (walk-in) link: copy it, or hand it to the device's
    // share sheet so the provider can send it by phone, WhatsApp, etc.
    const shareLinkInput = document.querySelector("#provider-share-link");
    const shareNotice = document.querySelector("#provider-share-notice");
    let shareNoticeTimer = null;
    function showShareNotice(message) {
      if (!shareNotice) return;
      shareNotice.textContent = message;
      shareNotice.hidden = false;
      window.clearTimeout(shareNoticeTimer);
      shareNoticeTimer = window.setTimeout(() => { shareNotice.hidden = true; }, 4000);
    }
    async function copyShareLink() {
      const link = shareLinkInput?.value || "";
      if (!link) return false;
      try {
        await navigator.clipboard.writeText(link);
        return true;
      } catch (error) {
        try {
          shareLinkInput.select();
          shareLinkInput.setSelectionRange(0, link.length);
          return document.execCommand("copy");
        } catch (fallbackError) {
          return false;
        }
      }
    }
    document.querySelector("#copy-provider-link")?.addEventListener("click", async () => {
      showShareNotice(await copyShareLink() ? "Link copied. Paste it anywhere to share it." : "Couldn't copy the link. Try the Share or WhatsApp button.");
    });
    // Print a clean shop poster (business name + big QR code) that the
    // provider can put up so customers scan and join the queue.
    document.querySelector("#print-qr-poster")?.addEventListener("click", () => {
      document.body.classList.add("printing-poster");
      const clear = () => document.body.classList.remove("printing-poster");
      window.addEventListener("afterprint", clear, { once: true });
      window.setTimeout(clear, 1500);
      window.print();
    });

    document.querySelector("#share-provider-link")?.addEventListener("click", async () => {
      const link = shareLinkInput?.value || "";
      if (!link) return;
      if (navigator.share) {
        try {
          await navigator.share({ title: "Join the queue on YouAreNext", text: "Join the queue on YouAreNext:", url: link });
          return;
        } catch (error) {
          if (error?.name === "AbortError") return;
        }
      }
      showShareNotice(await copyShareLink() ? "Link copied. Paste it anywhere to share it." : "Couldn't copy the link. Try the WhatsApp button.");
    });

    const presentationButton = document.querySelector("#toggle-presentation");
    const queueFilterHeading = document.querySelector(".heading-wait");
    let activeQueueFilter = "active";
    let activeServiceFilter = "all";
    presentationButton.addEventListener("click", () => {
      const expanded = presentationButton.getAttribute("aria-expanded") !== "true";
      providerPage.classList.toggle("presentation-expanded", expanded);
      providerPage.closest(".app-shell").classList.toggle("presentation-active", expanded);
      presentationButton.setAttribute("aria-expanded", String(expanded));
      presentationButton.textContent = expanded ? "Collapse display" : "Expand display";
      if (expanded) providerPage.querySelector('[data-provider-tab="queue"]')?.click();
    });

    function appendText(parent, tag, className, text) {
      const element = document.createElement(tag);
      if (className) element.className = className;
      element.textContent = text;
      parent.append(element);
      return element;
    }

    const REMOVE_REASON_LABELS = {
      no_show: "No-show",
      removed: "Removed",
      day_end: "Day ended",
    };

    function renderQueue(queues, filter = activeQueueFilter) {
      queueRows.replaceChildren();
      const showingCompleted = filter === "completed";
      const showingDequeued = filter === "dequeued";
      const servingCount = queues.filter((entry) => entry.status === "serving").length;
      const slotsFull = servingCount >= staffCount;
      const waitingPositions = new Map(
        queues
          .filter((entry) => entry.status === "waiting" && !entry.buffer)
          .map((entry, position) => [entry.id, position + 1]),
      );
      let visibleCount = 0;
      for (const [index, entry] of queues.entries()) {
        if (activeServiceFilter !== "all" && !(entry.customerService || "").split(", ").includes(activeServiceFilter)) continue;
        visibleCount += 1;
        const row = document.createElement("div");
        row.className = "queue-table-row";
        row.dataset.queueId = entry.id;
        const customer = document.createElement("div");
        customer.className = "customer-cell";
        appendText(customer, "span", `customer-avatar avatar-${index % 5 + 1}`, (entry.customerName || "Customer").slice(0, 2).toUpperCase());
        const customerText = document.createElement("span");
        const nameElement = appendText(customerText, "strong", "", entry.customerName || "Customer");
        nameElement.setAttribute("data-i18n-name", "");
        if (entry.tokenNumber) {
          appendText(customerText, "span", "token-badge", `Token ${entry.tokenNumber}`);
        }
        const details = [entry.customerPhone, entry.customerEmail, entry.customerAddress].filter(Boolean).join(" · ")
          || (entry.status === "serving" ? "Service in progress" : "Customer");
        appendText(customerText, "small", "customer-contact", details);
        customer.append(customerText);
        row.append(customer);
        const serviceCell = document.createElement("span");
        serviceCell.className = "service-cell";
        const serviceNames = (entry.customerService || "").split(", ").filter(Boolean);
        if (serviceNames.length) {
          for (const name of serviceNames) appendText(serviceCell, "span", "service-pill", name);
        } else {
          serviceCell.textContent = "—";
        }
        row.append(serviceCell);
        appendText(row, "span", "wait-cell", showingCompleted
          ? formatCompletedAt(entry.completedAt)
          : showingDequeued
            ? formatCompletedAt(entry.removedAt)
            : entry.status === "serving" ? "Now" : `~${entry.estimatedWait} min`);
        appendText(row, "span", "predicted-cell", !showingCompleted && !showingDequeued && entry.status === "waiting" && entry.predictedTurnAt
          ? new Date(entry.predictedTurnAt).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
          : "—");
        const action = document.createElement("span");
        action.className = "queue-row-action";
        if (showingCompleted) {
          appendText(action, "span", "table-status completed", "Completed");
          const restoreButton = appendText(action, "button", "button button-outline queue-action", "Restore to queue");
          restoreButton.type = "button";
          restoreButton.dataset.action = "restore";
          restoreButton.dataset.queueId = entry.id;
        } else if (showingDequeued) {
          appendText(action, "span", "table-status removed", REMOVE_REASON_LABELS[entry.removeReason] || "No-show");
          const button = appendText(action, "button", "button button-outline queue-action", "Restore");
          button.type = "button";
          button.dataset.action = "restore";
          button.dataset.queueId = entry.id;
        } else if (entry.status === "serving") {
          appendText(action, "span", "table-status next-up", "Serving");
          const button = appendText(action, "button", "button button-complete queue-action", "Complete");
          button.type = "button";
          button.dataset.action = "complete";
          button.dataset.queueId = entry.id;
          const backButton = appendText(action, "button", "button button-outline queue-action", "Back to waiting");
          backButton.type = "button";
          backButton.dataset.action = "unserve";
          backButton.dataset.queueId = entry.id;
        } else {
          if (entry.buffer) {
            appendText(action, "span", "table-status buffer", "Buffer waitlist");
          } else if (entry.carriedOver) {
            appendText(action, "span", "table-status carried", "Carried over");
          } else {
            appendText(action, "span", "table-status waiting", index === 0 ? "Next up" : "Waiting");
          }
          if (entry.movedToEnd) {
            appendText(action, "span", "table-status late", "Moved to end — late");
          }
          if (entry.arrived) {
            const arrivedBadge = appendText(action, "button", "table-status arrived queue-action", "Arrived ✓");
            arrivedBadge.type = "button";
            arrivedBadge.title = "Tap to undo this check-in";
            arrivedBadge.dataset.action = "unarrive";
            arrivedBadge.dataset.queueId = entry.id;
          } else if (!entry.buffer) {
            const arrivedButton = appendText(action, "button", "button button-outline queue-action", "Mark arrived");
            arrivedButton.type = "button";
            arrivedButton.dataset.action = "arrived";
            arrivedButton.dataset.queueId = entry.id;
          }
          const waitingPosition = waitingPositions.get(entry.id);
          if (waitingPosition && waitingPositions.size > 1) {
            const moveButton = appendText(action, "button", "button button-outline queue-action", "Move");
            moveButton.type = "button";
            moveButton.dataset.action = "move";
            moveButton.dataset.queueId = entry.id;
            moveButton.dataset.position = String(waitingPosition);
            moveButton.dataset.total = String(waitingPositions.size);
            moveButton.dataset.name = entry.customerName || "Customer";
          }
          if (entry.canUndoMove) {
            const undoButton = appendText(action, "button", "button button-outline queue-action", "Undo move");
            undoButton.type = "button";
            undoButton.dataset.action = "undo-move";
            undoButton.dataset.queueId = entry.id;
          }
          const button = appendText(action, "button", "button button-outline queue-action", "Start service");
          button.type = "button";
          button.dataset.action = "serve";
          button.dataset.queueId = entry.id;
          button.disabled = slotsFull;
          const removeButton = appendText(action, "button", "button button-outline queue-action queue-remove", "Remove");
          removeButton.type = "button";
          removeButton.dataset.action = "remove";
          removeButton.dataset.queueId = entry.id;
        }
        row.append(action);
        queueRows.append(row);
      }
      noWaiting.textContent = queues.length !== 0 && visibleCount === 0
        ? "No customers for this service."
        : showingCompleted ? "No completed services yet." : showingDequeued ? "No dequeued customers." : "No one waiting. Enjoy the breather.";
      noWaiting.hidden = visibleCount !== 0;
      queueCount.textContent = queues.length;
      const countLabel = queueCount.parentElement;
      countLabel.replaceChildren(queueCount);
      appendText(countLabel, "span", "", showingCompleted
        ? ` completed service${queues.length === 1 ? "" : "s"}`
        : showingDequeued
          ? ` dequeued customer${queues.length === 1 ? "" : "s"}`
          : ` customer${queues.length === 1 ? "" : "s"} in your queue`);
      queueFilterHeading.textContent = showingCompleted ? "COMPLETED" : showingDequeued ? "REMOVED" : "WAIT";
      callNextButton.hidden = showingCompleted || showingDequeued;
      if (!showingCompleted && !showingDequeued) {
        peopleMetric.textContent = queues.length;
        waitMetric.textContent = `${Math.ceil(queues.reduce((total, queue) => total + (queue.duration || serviceDuration), 0) / staffCount)} min`;
        callNextButton.disabled = queues.length === 0 || slotsFull;
      }
    }

    function formatCompletedAt(value) {
      if (!value) return "—";
      const date = new Date(value);
      return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
    }

    function selectQueueFilter(filter) {
      activeQueueFilter = filter;
      queueFilters.forEach((button) => {
        const selected = button.dataset.queueFilter === filter;
        button.classList.toggle("is-selected", selected);
        button.setAttribute("aria-pressed", String(selected));
      });
    }

    async function refreshProviderQueue() {
      const filter = activeQueueFilter;
      try {
        const response = await api(`/api/providers/${encodeURIComponent(providerId)}/queues?status=${filter}`);
        if (filter === activeQueueFilter) renderQueue(response.queues, filter);
      } catch (error) {
        showError(error.message);
      }
    }

    queueFilters.forEach((button) => {
      button.addEventListener("click", async () => {
        selectQueueFilter(button.dataset.queueFilter);
        await refreshProviderQueue();
      });
    });

    const liveQueueCard = document.querySelector(".live-queue-card");
    const serviceFilterSelect = document.querySelector("#queue-service-filter");
    const viewStorageKey = "smartqueue.providerView";
    let savedView = {};
    try {
      savedView = JSON.parse(window.localStorage.getItem(viewStorageKey) || "{}");
    } catch (error) {
      savedView = {};
    }
    function persistView() {
      const columns = {};
      document.querySelectorAll("[data-view-toggle]").forEach((toggle) => {
        columns[toggle.dataset.viewToggle] = toggle.checked;
      });
      try {
        window.localStorage.setItem(viewStorageKey, JSON.stringify({ columns, serviceFilter: activeServiceFilter }));
      } catch (error) {
        /* storage unavailable; view options still apply to this page */
      }
    }
    function applyViewToggles() {
      document.querySelectorAll("[data-view-toggle]").forEach((toggle) => {
        liveQueueCard.classList.toggle(`hide-${toggle.dataset.viewToggle}`, !toggle.checked);
      });
      persistView();
    }
    document.querySelectorAll("[data-view-toggle]").forEach((toggle) => {
      if (savedView.columns && toggle.dataset.viewToggle in savedView.columns) {
        toggle.checked = Boolean(savedView.columns[toggle.dataset.viewToggle]);
      }
      toggle.addEventListener("change", applyViewToggles);
    });
    if (serviceFilterSelect) {
      if (savedView.serviceFilter && [...serviceFilterSelect.options].some((option) => option.value === savedView.serviceFilter)) {
        activeServiceFilter = savedView.serviceFilter;
        serviceFilterSelect.value = activeServiceFilter;
      }
      serviceFilterSelect.addEventListener("change", async () => {
        activeServiceFilter = serviceFilterSelect.value;
        persistView();
        await refreshProviderQueue();
      });
    }
    applyViewToggles();
    if (activeServiceFilter !== "all") refreshProviderQueue();

    document.querySelector("#call-next").addEventListener("click", async () => {
      try {
        await api(`/api/providers/${encodeURIComponent(providerId)}/call-next`, { method: "POST" });
        window.location.reload();
      } catch (error) {
        showError(error.message);
      }
    });
    const MOVE_REASONS = [
      "Customer arrived — genuine delay",
      "Senior citizen / medical",
      "Regular customer",
      "Our mistake",
      "Other",
    ];
    function openMovePanel(button) {
      queueRows.querySelector(".move-panel")?.remove();
      const row = button.closest(".queue-table-row");
      const position = Number(button.dataset.position) || 2;
      const total = Number(button.dataset.total) || position;
      const panel = document.createElement("div");
      panel.className = "move-panel";
      appendText(panel, "strong", "move-panel-title", `Move ${button.dataset.name || "customer"} in the queue`);
      appendText(panel, "p", "move-panel-note", "A reason is required and is saved in Reports, so every move has a justification on record. You can undo the move afterwards.");
      const targetLabel = appendText(panel, "label", "move-panel-field", "Move to");
      const targetSelect = document.createElement("select");
      targetSelect.className = "move-target";
      const addOption = (value, label) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        targetSelect.append(option);
      };
      if (position > 1) addOption("next", "Make next");
      if (position > 2) addOption("up", "Move up one place");
      if (position < total - 1) addOption("down", "Move down one place");
      if (position < total) addOption("end", "Move to end");
      for (let place = 2; place < total; place += 1) {
        if (place !== position) addOption(String(place), `Position ${place}`);
      }
      targetLabel.append(targetSelect);
      panel.append(targetLabel);
      const reasonGroup = document.createElement("div");
      reasonGroup.className = "move-reasons";
      appendText(reasonGroup, "span", "move-reasons-label", "Reason");
      for (const reason of MOVE_REASONS) {
        const chip = document.createElement("label");
        chip.className = "move-reason-chip";
        const radio = document.createElement("input");
        radio.type = "radio";
        radio.name = "move-reason";
        radio.value = reason;
        chip.append(radio);
        appendText(chip, "span", "", reason);
        reasonGroup.append(chip);
      }
      panel.append(reasonGroup);
      const noteInput = document.createElement("input");
      noteInput.className = "move-note";
      noteInput.type = "text";
      noteInput.maxLength = 200;
      noteInput.placeholder = "Note (required for Other)";
      panel.append(noteInput);
      const actions = document.createElement("div");
      actions.className = "move-panel-actions";
      const confirmButton = appendText(actions, "button", "button button-dark", "Confirm move");
      confirmButton.type = "button";
      const cancelButton = appendText(actions, "button", "button button-outline", "Cancel");
      cancelButton.type = "button";
      panel.append(actions);
      cancelButton.addEventListener("click", () => panel.remove());
      confirmButton.addEventListener("click", async () => {
        const reason = panel.querySelector('input[name="move-reason"]:checked')?.value;
        if (!reason) {
          showError("Choose a reason for moving this customer.");
          return;
        }
        const rawTarget = targetSelect.value;
        const target = ["next", "up", "down", "end"].includes(rawTarget) ? rawTarget : Number(rawTarget);
        confirmButton.disabled = true;
        try {
          await api(`/api/providers/${encodeURIComponent(providerId)}/queues/${encodeURIComponent(button.dataset.queueId)}/move`, {
            method: "POST",
            body: JSON.stringify({ target, reason, note: noteInput.value.trim() }),
          });
          panel.remove();
          await refreshProviderQueue();
        } catch (error) {
          confirmButton.disabled = false;
          showError(error.message);
        }
      });
      row.after(panel);
      panel.scrollIntoView({ block: "nearest" });
    }
    queueRows.addEventListener("click", async (event) => {
      const button = event.target.closest(".queue-action");
      if (!button) return;
      if (button.dataset.action === "move") {
        openMovePanel(button);
        return;
      }
      if (button.dataset.action === "unarrive") {
        if (!window.confirm("Remove the arrived mark for this customer? They will no longer be protected from being moved to the end if late.")) return;
        button.disabled = true;
        try {
          await api(`/api/providers/${encodeURIComponent(providerId)}/queues/${encodeURIComponent(button.dataset.queueId)}/arrived`, {
            method: "POST",
            body: JSON.stringify({ arrived: false }),
          });
          await refreshProviderQueue();
        } catch (error) {
          button.disabled = false;
          showError(error.message);
        }
        return;
      }
      if (button.dataset.action === "undo-move") {
        button.disabled = true;
        try {
          await api(`/api/providers/${encodeURIComponent(providerId)}/queues/${encodeURIComponent(button.dataset.queueId)}/undo-move`, {
            method: "POST",
          });
          await refreshProviderQueue();
        } catch (error) {
          button.disabled = false;
          showError(error.message);
        }
        return;
      }
      if (button.dataset.action === "arrived") {
        button.disabled = true;
        try {
          await api(`/api/providers/${encodeURIComponent(providerId)}/queues/${encodeURIComponent(button.dataset.queueId)}/arrived`, {
            method: "POST",
            body: JSON.stringify({ arrived: true }),
          });
          await refreshProviderQueue();
        } catch (error) {
          button.disabled = false;
          showError(error.message);
        }
        return;
      }
      if (button.dataset.action === "remove") {
        const name = button.closest(".queue-table-row")?.querySelector(".customer-cell strong")?.textContent || "This customer";
        if (!window.confirm(`Remove ${name} from the queue? They will appear in the Dequeued tab and can be restored if they show up.`)) return;
      }
      if (button.dataset.action === "unserve") {
        if (!window.confirm("Send this customer back to the front of the waiting line? Use this if service was started by mistake.")) return;
      }
      if (button.dataset.action === "restore" && activeQueueFilter === "completed") {
        if (!window.confirm("Bring this customer back to the end of the queue? Use this if they were completed by mistake. Their recorded service time stays in the averages.")) return;
      }
      button.disabled = true;
      try {
        await api(`/api/providers/${encodeURIComponent(providerId)}/queues/${encodeURIComponent(button.dataset.queueId)}`, {
          method: "PATCH",
          body: JSON.stringify({ action: button.dataset.action }),
        });
        await refreshProviderQueue();
      } catch (error) {
        button.disabled = false;
        showError(error.message);
      }
    });
    document.querySelector("#walk-in-form")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const values = new FormData(form);
      const submit = form.querySelector('button[type="submit"]');
      const notice = document.querySelector("#walk-in-notice");
      const showNotice = (message, isError = false) => {
        if (!notice) return;
        notice.textContent = message;
        notice.classList.toggle("error", isError);
        notice.hidden = false;
      };
      submit.disabled = true;
      if (notice) notice.hidden = true;
      try {
        const result = await api(`/api/providers/${encodeURIComponent(providerId)}/walk-ins`, {
          method: "POST",
          body: JSON.stringify({
            name: values.get("name"),
            email: values.get("email"),
            phone: values.get("phone"),
            address: values.get("address"),
            services: values.getAll("services"),
          }),
        });
        form.reset();
        selectQueueFilter("active");
        await refreshProviderQueue();
        const tokenLabel = result.queue?.tokenNumber ? ` Token ${result.queue.tokenNumber}.` : "";
        showNotice(result.queue?.buffer ? `Added to the buffer waitlist — today's queue is full.${tokenLabel}` : `Walk-in added to the queue.${tokenLabel}`);
      } catch (error) {
        showNotice(error.message, true);
      } finally {
        submit.disabled = false;
      }
    });
    document.querySelector("#toggle-open").addEventListener("click", async () => {
      const currentStatus = document.querySelector("#provider-status").textContent;
      try {
        await api(`/api/providers/${encodeURIComponent(providerId)}`, {
          method: "PATCH",
          body: JSON.stringify({ status: currentStatus === "Open" ? "Paused" : "Open" }),
        });
        window.location.reload();
      } catch (error) {
        showError(error.message);
      }
    });
    document.querySelector("#toggle-freeze")?.addEventListener("click", async () => {
      const banner = document.querySelector("#frozen-banner");
      const frozen = Boolean(banner && !banner.hidden);
      try {
        await api(`/api/providers/${encodeURIComponent(providerId)}`, {
          method: "PATCH",
          body: JSON.stringify({ queueFrozen: !frozen }),
        });
        window.location.reload();
      } catch (error) {
        showError(error.message);
      }
    });
    document.querySelector("#close-day")?.addEventListener("click", async () => {
      if (!window.confirm("Close the queue for today? Everyone still waiting will be moved to Dequeued.")) return;
      try {
        await api(`/api/providers/${encodeURIComponent(providerId)}/close-day`, { method: "POST" });
        window.location.reload();
      } catch (error) {
        showError(error.message);
      }
    });
    document.querySelector("#provider-photo-form")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const submit = form.querySelector('button[type="submit"]');
      submit.disabled = true;
      try {
        const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
        const response = await fetch(`/api/providers/${encodeURIComponent(providerId)}/photo`, {
          method: "POST",
          headers: csrfToken ? { "X-CSRF-Token": csrfToken } : {},
          body: new FormData(form),
        });
        const body = await response.json();
        if (!response.ok) throw new Error(body.error || `Request failed (${response.status}).`);
        window.location.reload();
      } catch (error) {
        showError(error.message);
      } finally {
        submit.disabled = false;
      }
    });
    document.querySelector("#provider-settings")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const values = new FormData(form);
      const serviceDurations = {};
      form.querySelectorAll(".service-duration-input").forEach((input) => {
        const minutes = Number(input.value);
        if (input.value.trim() !== "" && Number.isInteger(minutes) && minutes >= 1 && minutes <= 180) {
          serviceDurations[input.dataset.service] = minutes;
        }
      });
      try {
        await api(`/api/providers/${encodeURIComponent(providerId)}`, {
          method: "PATCH",
          body: JSON.stringify({
            name: values.get("name"),
            category: values.get("category"),
            address: values.get("address"),
            country: values.get("country"),
            state: values.get("state"),
            city: values.get("city"),
            postalCode: values.get("postalCode"),
            description: values.get("description"),
            contactEmail: values.get("contactEmail"),
            contactPhone: values.get("contactPhone"),
            services: values.get("services").split(",").map((service) => service.trim()).filter(Boolean),
            operationDays: [...form.querySelectorAll('input[name="operationDays"]:checked')].map((input) => input.value),
            serviceDuration: Number(values.get("serviceDuration")),
            staffCount: Number(values.get("staffCount")),
            serviceDurations,
            openTime: values.get("openTime") || "",
            closeTime: values.get("closeTime") || "",
            timezone: values.get("timezone"),
            bufferMinutes: Number(values.get("bufferMinutes")),
            carryForwardQueue: form.querySelector('[name="carryForwardQueue"]')?.checked === true,
            privateListing: form.querySelector('[name="privateListing"]')?.checked === true,
          }),
        });
        window.location.reload();
      } catch (error) {
        showError(error.message);
      }
    });
    const providerTabs = [...providerPage.querySelectorAll("[data-provider-tab]")];
    const providerPanels = [...providerPage.querySelectorAll("[data-provider-panel]")];
    function selectProviderTab(name) {
      providerTabs.forEach((tab) => {
        const selected = tab.dataset.providerTab === name;
        tab.classList.toggle("is-selected", selected);
        tab.setAttribute("aria-selected", String(selected));
      });
      providerPanels.forEach((panel) => {
        panel.hidden = panel.dataset.providerPanel !== name;
      });
      try {
        window.localStorage.setItem("smartqueue.providerTab", name);
      } catch (error) {
        // Storage unavailable; tabs still work for this visit.
      }
    }
    if (providerTabs.length) {
      providerTabs.forEach((tab) => {
        tab.addEventListener("click", () => selectProviderTab(tab.dataset.providerTab));
      });
      let initialProviderTab = "queue";
      try {
        const saved = window.localStorage.getItem("smartqueue.providerTab");
        if (providerTabs.some((tab) => tab.dataset.providerTab === saved)) initialProviderTab = saved;
      } catch (error) {
        // Storage unavailable; start on Queue.
      }
      selectProviderTab(initialProviderTab);
    }
    let refreshReport = null;
    const reportsCard = document.querySelector("#reports-card");
    if (reportsCard) {
      const reportStats = reportsCard.querySelector("#report-stats");
      const reportServices = reportsCard.querySelector("#report-services");
      const reportLabel = reportsCard.querySelector("#report-label");
      const reportButtons = [...reportsCard.querySelectorAll("[data-report-period]")];
      let activeReportPeriod = "day";
      async function loadReport(period) {
        activeReportPeriod = period;
        reportButtons.forEach((button) => {
          const selected = button.dataset.reportPeriod === period;
          button.classList.toggle("is-selected", selected);
          button.setAttribute("aria-pressed", String(selected));
        });
        try {
          const response = await api(`/api/providers/${encodeURIComponent(providerId)}/reports?period=${period}`);
          const report = response.report;
          reportLabel.textContent = report.label;
          reportStats.replaceChildren();
          const stats = [
            ["Customers served", report.served],
            ["Joined the queue", report.joined],
            ["No-shows", report.noShows],
            ["Removed", report.removed],
            ["Cleared at day end", report.clearedDayEnd],
            ["Average wait", `${report.avgWaitMinutes} min`],
            ["Average service", `${report.avgServiceMinutes} min`],
            ["Total service time", `${report.totalServiceMinutes} min`],
          ];
          for (const [label, value] of stats) {
            const box = document.createElement("div");
            box.className = "report-stat";
            appendText(box, "span", "", label);
            appendText(box, "strong", "", String(value));
            reportStats.append(box);
          }
          const reportChart = reportsCard.querySelector("#report-chart");
          reportChart.replaceChildren();
          if (report.services.length) {
            const maxCount = Math.max(...report.services.map((service) => service.count));
            const sortedServices = [...report.services].sort((a, b) => b.count - a.count);
            for (const service of sortedServices) {
              const barRow = document.createElement("div");
              barRow.className = "health-bar-row";
              appendText(barRow, "span", "health-bar-name", service.name);
              const track = document.createElement("div");
              track.className = "health-bar-track";
              const fill = document.createElement("div");
              fill.className = "health-bar-fill";
              fill.style.width = maxCount ? `${Math.max(3, (service.count / maxCount) * 100)}%` : "0%";
              track.append(fill);
              barRow.append(track);
              appendText(barRow, "span", "health-bar-value", service.avgMinutes === null ? `${service.count} done` : `${service.count} done · ${service.avgMinutes} min`);
              reportChart.append(barRow);
            }
          }
          reportServices.replaceChildren();
          if (!report.services.length) {
            appendText(reportServices, "p", "report-empty", "No completed services in this period yet.");
          } else {
            const head = document.createElement("div");
            head.className = "report-service-row report-service-head";
            appendText(head, "span", "", "Service");
            appendText(head, "span", "", "Times done");
            appendText(head, "span", "", "Avg. time");
            reportServices.append(head);
            for (const service of report.services) {
              const row = document.createElement("div");
              row.className = "report-service-row";
              appendText(row, "span", "", service.name);
              appendText(row, "span", "", String(service.count));
              appendText(row, "span", "", service.avgMinutes === null ? "—" : `${service.avgMinutes} min`);
              reportServices.append(row);
            }
          }
          const queueChanges = reportsCard.querySelector("#report-queue-changes");
          if (queueChanges) {
            queueChanges.replaceChildren();
            const changes = report.queueChanges || [];
            appendText(queueChanges, "h3", "queue-changes-heading", "Queue changes");
            appendText(queueChanges, "p", "queue-changes-note", "Late customers moved to the end, provider upgrades with their justification, and check-ins.");
            if (!changes.length) {
              appendText(queueChanges, "p", "report-empty", "No queue changes in this period yet.");
            } else {
              const labels = {
                late_demotion: "Moved to end — late",
                upgrade: "Moved up by provider",
                move_down: "Moved down by provider",
                undo_move: "Move undone",
                arrived: "Marked arrived",
                arrival_removed: "Arrival mark removed",
                back_to_waiting: "Returned to waiting",
                restored_from_completed: "Restored after completion",
              };
              for (const change of changes) {
                const row = document.createElement("div");
                row.className = "queue-change-row";
                const who = change.tokenNumber
                  ? `${change.customerName} (Token ${change.tokenNumber})`
                  : change.customerName;
                const places = change.from && change.to
                  ? ` · place ${change.from} → ${change.to}`
                  : "";
                const why = change.reason ? ` · ${change.reason}` : "";
                const note = change.note ? ` — ${change.note}` : "";
                appendText(row, "span", "queue-change-main", `${labels[change.type] || change.type}: ${who}${places}${why}${note}`);
                appendText(row, "span", "queue-change-time", formatCompletedAt(change.at));
                queueChanges.append(row);
              }
            }
          }
        } catch (error) {
          showError(error.message);
        }
      }
      reportButtons.forEach((button) => {
        button.addEventListener("click", () => loadReport(button.dataset.reportPeriod));
      });
      loadReport("day");
      refreshReport = () => loadReport(activeReportPeriod);
    }

    const providerReviewsList = document.querySelector("#provider-reviews-list");
    if (providerReviewsList) {
      const loadProviderReviews = async () => {
        try {
          const data = await api(`/api/providers/${encodeURIComponent(providerId)}/reviews`);
          const summary = document.querySelector("#provider-reviews-summary");
          if (summary) {
            summary.textContent = data.total ? `★ ${data.rating} (${data.total})` : "";
          }
          providerReviewsList.replaceChildren();
          if (!data.reviews.length) {
            const empty = document.createElement("p");
            empty.textContent = "No reviews yet. Customers can rate a visit once it is completed.";
            providerReviewsList.append(empty);
            return;
          }
          for (const review of data.reviews) {
            const row = document.createElement("div");
            row.className = "provider-review-row";
            const head = document.createElement("p");
            head.className = "provider-review-head";
            const stars = document.createElement("span");
            stars.className = "review-stars";
            stars.textContent = `${"★".repeat(review.rating)}${"☆".repeat(5 - review.rating)}`;
            head.append(stars);
            appendText(head, "strong", "", ` ${review.customerName}`);
            const when = document.createElement("span");
            when.className = "provider-review-date";
            when.textContent = review.createdAt
              ? ` · ${new Date(review.createdAt).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" })}`
              : "";
            head.append(when);
            row.append(head);
            if (review.comment) {
              appendText(row, "p", "provider-review-comment", review.comment);
            }
            providerReviewsList.append(row);
          }
        } catch (error) {
          showError(error.message);
        }
      };
      loadProviderReviews();
    }

    const refreshDashboardButton = document.querySelector("#refresh-dashboard");
    if (refreshDashboardButton) {
      refreshDashboardButton.addEventListener("click", async () => {
        refreshDashboardButton.disabled = true;
        try {
          await refreshProviderQueue();
          if (refreshReport) await refreshReport();
        } finally {
          refreshDashboardButton.disabled = false;
        }
      });
    }
    window.setInterval(() => { if (refreshReport) refreshReport(); }, 300000);

    window.setInterval(refreshProviderQueue, 10000);
  }

  const adminDashboard = document.querySelector("[data-admin-dashboard]");
  if (adminDashboard) {
    const adminTabs = [...adminDashboard.querySelectorAll("[data-admin-tab]")];
    const adminPanels = [...adminDashboard.querySelectorAll("[data-admin-panel]")];
    function selectAdminTab(name) {
      adminTabs.forEach((tab) => {
        const selected = tab.dataset.adminTab === name;
        tab.classList.toggle("is-selected", selected);
        tab.setAttribute("aria-selected", String(selected));
      });
      adminPanels.forEach((panel) => {
        panel.hidden = panel.dataset.adminPanel !== name;
      });
      try {
        window.localStorage.setItem("smartqueue.adminTab", name);
      } catch (error) {
        // Storage unavailable; tabs still work for this visit.
      }
    }
    if (adminTabs.length) {
      adminTabs.forEach((tab) => {
        tab.addEventListener("click", () => selectAdminTab(tab.dataset.adminTab));
      });
      let initialTab = "approvals";
      try {
        const saved = window.localStorage.getItem("smartqueue.adminTab");
        if (adminTabs.some((tab) => tab.dataset.adminTab === saved)) initialTab = saved;
      } catch (error) {
        // Storage unavailable; start on Approvals.
      }
      selectAdminTab(initialTab);
    }
    const adminReports = adminDashboard.querySelector("[data-admin-reports]");
    if (adminReports) {
      const adminReportStats = adminReports.querySelector("#admin-report-stats");
      const adminReportLabel = adminReports.querySelector("#admin-report-label");
      const adminReportCategories = adminReports.querySelector("#admin-report-categories");
      const adminReportProviders = adminReports.querySelector("#admin-report-providers");
      const adminReportEmpty = adminReports.querySelector("#admin-report-empty");
      const adminReportButtons = [...adminReports.querySelectorAll("[data-admin-report-period]")];
      function adminAppendText(parent, tag, text) {
        const element = document.createElement(tag);
        element.textContent = text;
        parent.append(element);
        return element;
      }
      function adminReportRow(cells, markFirstAsName) {
        const row = document.createElement("tr");
        cells.forEach((cell, index) => {
          const td = document.createElement("td");
          if (markFirstAsName && index === 0) td.setAttribute("data-i18n-name", "");
          td.textContent = cell;
          row.append(td);
        });
        return row;
      }
      async function loadAdminReport(period) {
        adminReportButtons.forEach((button) => {
          const selected = button.dataset.adminReportPeriod === period;
          button.classList.toggle("is-selected", selected);
          button.setAttribute("aria-pressed", String(selected));
        });
        try {
          const response = await api(`/api/admin/reports?period=${period}`);
          const report = response.report;
          adminReportLabel.textContent = report.label;
          adminReportStats.replaceChildren();
          const totals = report.totals;
          const stats = [
            ["Customers served", totals.served],
            ["Joined the queue", totals.joined],
            ["No-shows", totals.noShows],
            ["Removed", totals.removed],
            ["Cleared at day end", totals.clearedDayEnd],
            ["Average wait", `${totals.avgWaitMinutes} min`],
            ["Average service", `${totals.avgServiceMinutes} min`],
            ["Total service time", `${totals.totalServiceMinutes} min`],
          ];
          for (const [label, value] of stats) {
            const box = document.createElement("div");
            box.className = "report-stat";
            adminAppendText(box, "span", label);
            adminAppendText(box, "strong", String(value));
            adminReportStats.append(box);
          }
          const healthMix = adminReports.querySelector("#admin-health-mix");
          const healthLegend = adminReports.querySelector("#admin-health-legend");
          const healthBars = adminReports.querySelector("#admin-health-bars");
          healthMix.replaceChildren();
          healthLegend.replaceChildren();
          healthBars.replaceChildren();
          const outcomes = [
            ["Served", totals.served, "seg-served"],
            ["No-shows", totals.noShows, "seg-noshow"],
            ["Removed", totals.removed, "seg-removed"],
            ["Cleared at day end", totals.clearedDayEnd, "seg-cleared"],
          ];
          const outcomeTotal = outcomes.reduce((sum, [, count]) => sum + count, 0);
          for (const [label, count, className] of outcomes) {
            if (!count || !outcomeTotal) continue;
            const segment = document.createElement("div");
            segment.className = className;
            segment.style.width = `${(count / outcomeTotal) * 100}%`;
            healthMix.append(segment);
            const item = document.createElement("span");
            item.className = "health-legend-item";
            const dot = document.createElement("i");
            dot.className = className;
            item.append(dot);
            item.append(document.createTextNode(`${label}: ${count} (${Math.round((count / outcomeTotal) * 100)}%)`));
            healthLegend.append(item);
          }
          if (!outcomeTotal) {
            const note = document.createElement("p");
            note.className = "report-empty";
            note.textContent = "No completed outcomes in this period yet.";
            healthBars.append(note);
          }
          const maxServed = Math.max(0, ...report.byProvider.map((row) => row.served));
          const activeProviders = report.byProvider
            .filter((row) => row.served || row.joined)
            .slice(0, 10);
          for (const row of activeProviders) {
            const barRow = document.createElement("div");
            barRow.className = "health-bar-row";
            const name = document.createElement("span");
            name.className = "health-bar-name";
            name.setAttribute("data-i18n-name", "");
            name.textContent = row.name;
            const track = document.createElement("div");
            track.className = "health-bar-track";
            const fill = document.createElement("div");
            fill.className = "health-bar-fill";
            fill.style.width = maxServed ? `${Math.max(3, (row.served / maxServed) * 100)}%` : "0%";
            track.append(fill);
            const value = document.createElement("span");
            value.className = "health-bar-value";
            value.textContent = `${row.served} served`;
            barRow.append(name, track, value);
            healthBars.append(barRow);
          }
          adminReportCategories.replaceChildren();
          for (const row of report.byCategory) {
            adminReportCategories.append(adminReportRow([
              row.category,
              String(row.providers),
              String(row.served),
              String(row.joined),
              String(row.noShows),
              String(row.removed),
              `${row.avgWaitMinutes} min`,
              `${row.avgServiceMinutes} min`,
            ], false));
          }
          adminReportProviders.replaceChildren();
          for (const row of report.byProvider) {
            adminReportProviders.append(adminReportRow([
              row.name,
              row.category,
              String(row.served),
              String(row.joined),
              String(row.noShows),
              String(row.removed),
              `${row.avgWaitMinutes} min`,
              `${row.avgServiceMinutes} min`,
            ], true));
          }
          adminReportEmpty.hidden = report.byProvider.length !== 0;
        } catch (error) {
          showError(error.message);
        }
      }
      adminReportButtons.forEach((button) => {
        button.addEventListener("click", () => loadAdminReport(button.dataset.adminReportPeriod));
      });
      loadAdminReport("day");
    }
    const adminInquiries = adminDashboard.querySelector("[data-admin-inquiries]");
    if (adminInquiries) {
      const inquiriesList = adminInquiries.querySelector("#admin-inquiries-list");
      const inquiriesEmpty = adminInquiries.querySelector("#admin-inquiries-empty");
      const inquiriesNotice = adminInquiries.querySelector("#admin-inquiries-notice");
      const inquiriesRefresh = adminInquiries.querySelector("#admin-inquiries-refresh");
      function inquiryText(parent, tag, text) {
        const element = document.createElement(tag);
        element.textContent = text;
        parent.append(element);
        return element;
      }
      function inquiryNotice(message, isError) {
        inquiriesNotice.hidden = !message;
        inquiriesNotice.textContent = message || "";
        inquiriesNotice.classList.toggle("error", Boolean(isError));
      }
      async function loadAdminInquiries() {
        try {
          const response = await api("/api/admin/contact-inquiries");
          const inquiries = response.inquiries || [];
          inquiriesList.replaceChildren();
          inquiriesEmpty.hidden = inquiries.length !== 0;
          for (const inquiry of inquiries) {
            const row = document.createElement("article");
            row.className = "admin-inquiry-row";
            const head = document.createElement("div");
            head.className = "admin-inquiry-head";
            const name = inquiryText(head, "strong", inquiry.name || "Visitor");
            name.setAttribute("data-i18n-name", "");
            const when = new Date(inquiry.createdAt);
            inquiryText(head, "small", Number.isNaN(when.getTime()) ? "" : when.toLocaleString());
            row.append(head);
            const contactBits = [];
            if (inquiry.email) contactBits.push(inquiry.email);
            if (inquiry.phone) contactBits.push(inquiry.phone);
            if (contactBits.length) inquiryText(row, "p", contactBits.join(" · ")).className = "admin-inquiry-contact";
            inquiryText(row, "p", inquiry.message || "").className = "admin-inquiry-message";
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "button button-outline";
            remove.textContent = "Delete";
            remove.addEventListener("click", async () => {
              remove.disabled = true;
              try {
                await api(`/api/admin/contact-inquiries/${inquiry.id}`, { method: "DELETE" });
                inquiryNotice("Inquiry deleted.", false);
                await loadAdminInquiries();
              } catch (error) {
                inquiryNotice(error.message, true);
                remove.disabled = false;
              }
            });
            row.append(remove);
            inquiriesList.append(row);
          }
        } catch (error) {
          inquiryNotice(error.message, true);
        }
      }
      inquiriesRefresh.addEventListener("click", loadAdminInquiries);
      const inquiriesTab = adminTabs.find((tab) => tab.dataset.adminTab === "inquiries");
      if (inquiriesTab) inquiriesTab.addEventListener("click", loadAdminInquiries);
      loadAdminInquiries();
    }
    // Admin user growth: totals plus new signups per day, week, and month.
    const adminUsers = adminDashboard.querySelector("[data-admin-users]");
    if (adminUsers) {
      const userStats = adminUsers.querySelector("#admin-user-stats");
      const userNotice = adminUsers.querySelector("#admin-users-notice");
      const userRefresh = adminUsers.querySelector("#admin-users-refresh");
      function userText(parent, tag, text) {
        const element = document.createElement(tag);
        element.textContent = text;
        parent.append(element);
        return element;
      }
      function userStatBox(label, value) {
        const box = document.createElement("div");
        box.className = "report-stat";
        userText(box, "span", label);
        userText(box, "strong", String(value));
        userStats.append(box);
      }
      function userRow(tbody, counts) {
        const row = document.createElement("tr");
        userText(row, "td", counts.label);
        userText(row, "td", String(counts.customers));
        userText(row, "td", String(counts.providers));
        userText(row, "td", String(counts.total));
        tbody.append(row);
      }
      function userNoticeShow(message, isError = false) {
        userNotice.textContent = message;
        userNotice.hidden = !message;
        userNotice.classList.toggle("error", Boolean(isError));
      }
      async function loadAdminUsers() {
        try {
          const response = await api("/api/admin/user-stats");
          const users = response.users || {};
          userStats.replaceChildren();
          userStatBox("Total users", users.totals?.total ?? 0);
          userStatBox("Customers", users.totals?.customers ?? 0);
          userStatBox("Providers", users.totals?.providers ?? 0);
          userStatBox("New today", users.newToday?.total ?? 0);
          userStatBox("New this week", users.newThisWeek?.total ?? 0);
          userStatBox("New this month", users.newThisMonth?.total ?? 0);
          for (const [selector, rows] of [
            ["#admin-user-daily", users.daily || []],
            ["#admin-user-weekly", users.weekly || []],
            ["#admin-user-monthly", users.monthly || []],
          ]) {
            const tbody = adminUsers.querySelector(selector);
            tbody.replaceChildren();
            rows.forEach((counts) => userRow(tbody, counts));
          }
          userNoticeShow("");
        } catch (error) {
          userNoticeShow(error.message, true);
        }
      }
      userRefresh.addEventListener("click", loadAdminUsers);
      const usersTab = adminTabs.find((tab) => tab.dataset.adminTab === "users");
      if (usersTab) usersTab.addEventListener("click", loadAdminUsers);
      loadAdminUsers();
      // Admin password reset for users who forgot theirs and reached out.
      const userSearchInput = adminUsers.querySelector("#admin-user-search");
      const userSearchButton = adminUsers.querySelector("#admin-user-search-button");
      const userResults = adminUsers.querySelector("#admin-user-results");
      function buildUserPasswordForm(user, toggleButton) {
        const form = document.createElement("form");
        form.className = "admin-user-password-form";
        form.hidden = true;
        const passwordLabel = document.createElement("label");
        passwordLabel.textContent = "New password";
        const passwordInput = document.createElement("input");
        passwordInput.type = "password";
        passwordInput.required = true;
        passwordInput.minLength = 10;
        passwordInput.maxLength = 128;
        passwordInput.autocomplete = "new-password";
        passwordLabel.append(passwordInput);
        const confirmLabel = document.createElement("label");
        confirmLabel.textContent = "Confirm password";
        const confirmInput = document.createElement("input");
        confirmInput.type = "password";
        confirmInput.required = true;
        confirmInput.minLength = 10;
        confirmInput.maxLength = 128;
        confirmInput.autocomplete = "new-password";
        confirmLabel.append(confirmInput);
        const saveButton = document.createElement("button");
        saveButton.className = "button button-dark";
        saveButton.type = "submit";
        saveButton.textContent = "Save password";
        const cancelButton = document.createElement("button");
        cancelButton.className = "button button-outline";
        cancelButton.type = "button";
        cancelButton.textContent = "Cancel";
        cancelButton.addEventListener("click", () => {
          form.hidden = true;
          toggleButton.setAttribute("aria-expanded", "false");
        });
        form.append(passwordLabel, confirmLabel, saveButton, cancelButton);
        form.addEventListener("submit", async (event) => {
          event.preventDefault();
          if (passwordInput.value !== confirmInput.value) {
            userNoticeShow("The passwords do not match.", true);
            return;
          }
          try {
            const payload = {};
            payload["password"] = passwordInput.value;
            payload["confirmPassword"] = confirmInput.value;
            await api(`/api/admin/users/${encodeURIComponent(user.id)}/password`, {
              method: "POST",
              body: JSON.stringify(payload),
            });
            form.hidden = true;
            toggleButton.setAttribute("aria-expanded", "false");
            passwordInput.value = "";
            confirmInput.value = "";
            userNoticeShow(`Password updated for ${user.name || user.email || "the user"}. Share it with them and ask them to log in and change it.`);
          } catch (error) {
            userNoticeShow(error.message, true);
          }
        });
        return form;
      }
      async function searchAdminUsers() {
        try {
          const response = await api(`/api/admin/users?q=${encodeURIComponent(userSearchInput.value.trim())}`);
          const users = response.users || [];
          userResults.replaceChildren();
          if (!users.length) {
            userText(userResults, "p", "No accounts match that search.");
            return;
          }
          for (const user of users) {
            const row = document.createElement("article");
            row.className = "admin-user-row";
            const details = document.createElement("div");
            const name = userText(details, "strong", user.name || "Unnamed user");
            name.setAttribute("data-i18n-name", "");
            const bits = [user.role === "provider" ? "Provider" : "Customer"];
            if (user.email) bits.push(user.email);
            if (user.phone) bits.push(user.phone);
            userText(details, "small", bits.join(" · "));
            const toggleButton = document.createElement("button");
            toggleButton.className = "button button-outline";
            toggleButton.type = "button";
            toggleButton.textContent = "Set password";
            toggleButton.setAttribute("aria-expanded", "false");
            const form = buildUserPasswordForm(user, toggleButton);
            toggleButton.addEventListener("click", () => {
              form.hidden = !form.hidden;
              toggleButton.setAttribute("aria-expanded", String(!form.hidden));
            });
            row.append(details, toggleButton, form);
            userResults.append(row);
          }
          userNoticeShow("");
        } catch (error) {
          userNoticeShow(error.message, true);
        }
      }
      userSearchButton.addEventListener("click", searchAdminUsers);
      userSearchInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          searchAdminUsers();
        }
      });
    }
    // Admin provider management: see and adjust every provider setting,
    // and see who joined the queue and who was served.
    function manageAppendText(parent, tag, text) {
      const element = document.createElement(tag);
      element.textContent = text;
      parent.append(element);
      return element;
    }
    const manageLocations = JSON.parse(adminDashboard.querySelector("#provider-locations-data")?.textContent || "{}");
    const manageTimezones = JSON.parse(adminDashboard.querySelector("#provider-timezones-data")?.textContent || "{}");
    const manageCategories = JSON.parse(adminDashboard.querySelector("#provider-categories-data")?.textContent || "[]");
    const MANAGE_WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    const VISIT_STATUS_LABELS = { waiting: "Waiting", serving: "Serving now", completed: "Completed", no_show: "Dequeued" };
    function manageField(labelText, input) {
      const label = document.createElement("label");
      label.append(document.createTextNode(labelText), input);
      return label;
    }
    function manageInput(type, value) {
      const input = document.createElement("input");
      input.type = type;
      input.value = value ?? "";
      return input;
    }
    function manageSelect(pairs, value) {
      const select = document.createElement("select");
      for (const [optionValue, text] of pairs) {
        const option = document.createElement("option");
        option.value = optionValue;
        option.textContent = text;
        select.append(option);
      }
      select.value = value ?? "";
      return select;
    }
    function formatVisitTime(iso) {
      if (!iso) return "";
      const date = new Date(iso);
      return Number.isNaN(date.getTime()) ? "" : date.toLocaleString([], { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
    }
    async function loadAdminVisits(panel, providerId, status) {
      const list = panel.querySelector("[data-admin-visits-list]");
      list.innerHTML = "";
      manageAppendText(list, "p", "Loading…");
      try {
        const data = await api(`/api/admin/providers/${encodeURIComponent(providerId)}/queues?status=${status}`);
        list.innerHTML = "";
        if (!data.queues.length) {
          manageAppendText(list, "p", "No visits in this view yet.");
          return;
        }
        for (const entry of data.queues) {
          const row = document.createElement("div");
          row.className = "admin-visit-row";
          const name = document.createElement("strong");
          name.textContent = entry.customerName || "Customer";
          const service = document.createElement("span");
          service.textContent = entry.customerService || entry.service || "";
          const state = document.createElement("span");
          state.className = "visit-status";
          state.textContent = VISIT_STATUS_LABELS[entry.status] || entry.status;
          row.append(name, service, state);
          const contact = [entry.customerEmail, entry.customerPhone].filter(Boolean).join(" · ");
          if (contact) {
            const contactSpan = document.createElement("span");
            contactSpan.textContent = contact;
            row.append(contactSpan);
          }
          const when = document.createElement("span");
          when.textContent = entry.status === "completed" && entry.completedAt
            ? `Joined ${formatVisitTime(entry.createdAt)} · Done ${formatVisitTime(entry.completedAt)}`
            : entry.status === "no_show" && entry.removedAt
              ? `Joined ${formatVisitTime(entry.createdAt)} · Removed ${formatVisitTime(entry.removedAt)}`
              : `Joined ${formatVisitTime(entry.createdAt)}`;
          row.append(when);
          list.append(row);
        }
      } catch (error) {
        showError(error.message);
      }
    }
    function buildAdminManagePanel(panel, provider) {
      const providerId = String(provider.id);
      manageAppendText(panel, "h3", "Provider settings");
      const form = document.createElement("form");
      form.className = "admin-manage-form";
      const fields = {};
      fields.name = manageInput("text", provider.name);
      fields.category = manageSelect(manageCategories.map((category) => [category, category]), provider.category);
      fields.address = manageInput("text", provider.address);
      fields.country = manageSelect([["", "Choose a country"], ...Object.keys(manageLocations).map((country) => [country, country])], provider.country || "");
      fields.state = document.createElement("select");
      const fillStates = (selected) => {
        const states = manageLocations[fields.country.value] || [];
        fields.state.innerHTML = "";
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = fields.country.value ? "Choose a state" : "Choose a country first";
        fields.state.append(placeholder);
        for (const stateName of states) {
          const option = document.createElement("option");
          option.value = stateName;
          option.textContent = stateName;
          fields.state.append(option);
        }
        fields.state.value = states.includes(selected) ? selected : "";
        fields.state.disabled = !fields.country.value;
      };
      fields.country.addEventListener("change", () => fillStates(""));
      fillStates(provider.state || "");
      fields.city = manageInput("text", provider.city || "");
      fields.postalCode = manageInput("text", provider.postalCode || "");
      fields.description = manageInput("text", provider.description || "");
      fields.contactEmail = manageInput("email", provider.contactEmail || "");
      fields.contactPhone = manageInput("tel", provider.contactPhone || "");
      fields.services = manageInput("text", (provider.services || []).join(", "));
      fields.serviceDuration = manageInput("number", provider.serviceDuration ?? 15);
      fields.staffCount = manageInput("number", provider.staffCount ?? 1);
      fields.openTime = manageInput("time", provider.openTime || "");
      fields.closeTime = manageInput("time", provider.closeTime || "");
      fields.timezone = manageSelect(Object.entries(manageTimezones), provider.timezone || "Asia/Kolkata");
      fields.bufferMinutes = manageInput("number", provider.bufferMinutes ?? 60);
      fields.status = manageSelect([["Open", "Open"], ["Paused", "Paused"]], provider.status || "Open");
      form.append(
        manageField("Business name", fields.name),
        manageField("Category", fields.category),
        manageField("Address", fields.address),
        manageField("Country", fields.country),
        manageField("State", fields.state),
        manageField("City", fields.city),
        manageField("ZIP / PIN code", fields.postalCode),
        manageField("Tagline", fields.description),
        manageField("Business contact email", fields.contactEmail),
        manageField("Business contact phone", fields.contactPhone),
        manageField("Services (comma separated)", fields.services),
        manageField("Average service time (minutes)", fields.serviceDuration),
        manageField("Staff serving at the same time", fields.staffCount),
        manageField("Opening time", fields.openTime),
        manageField("Closing time", fields.closeTime),
        manageField("Timezone", fields.timezone),
        manageField("Daily buffer (minutes)", fields.bufferMinutes),
        manageField("Queue status", fields.status),
      );
      const daysWrap = document.createElement("div");
      daysWrap.className = "admin-manage-days";
      const dayBoxes = {};
      for (const day of MANAGE_WEEKDAYS) {
        const label = document.createElement("label");
        label.className = "day-option";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = (provider.operationDays || []).includes(day);
        dayBoxes[day] = box;
        label.append(box, document.createTextNode(day));
        daysWrap.append(label);
      }
      const daysField = document.createElement("label");
      daysField.append(document.createTextNode("Days open"), daysWrap);
      form.append(daysField);
      const checkField = (text, checked) => {
        const label = document.createElement("label");
        label.className = "checkbox-label";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = Boolean(checked);
        label.append(box, document.createTextNode(text));
        return { label, box };
      };
      const carry = checkField("Carry yesterday’s waiting customers into the next day", provider.carryForwardQueue);
      const priv = checkField("Keep listing private", provider.privateListing);
      const frozen = checkField("Freeze queue (no new joins)", provider.queueFrozen);
      form.append(carry.label, priv.label, frozen.label);
      panel.append(form);
      const saveRow = document.createElement("div");
      saveRow.className = "provider-share-actions";
      const saveButton = document.createElement("button");
      saveButton.type = "button";
      saveButton.className = "button button-dark";
      saveButton.textContent = "Save settings";
      const notice = document.createElement("p");
      notice.className = "admin-manage-notice";
      notice.hidden = true;
      saveRow.append(saveButton);
      panel.append(saveRow, notice);
      saveButton.addEventListener("click", async () => {
        saveButton.disabled = true;
        try {
          await api(`/api/admin/providers/${encodeURIComponent(providerId)}`, {
            method: "PATCH",
            body: JSON.stringify({
              name: fields.name.value,
              category: fields.category.value,
              address: fields.address.value,
              country: fields.country.value,
              state: fields.state.value,
              city: fields.city.value,
              postalCode: fields.postalCode.value,
              description: fields.description.value,
              contactEmail: fields.contactEmail.value,
              contactPhone: fields.contactPhone.value,
              services: fields.services.value.split(",").map((service) => service.trim()).filter(Boolean),
              serviceDuration: Number(fields.serviceDuration.value),
              staffCount: Number(fields.staffCount.value),
              openTime: fields.openTime.value || "",
              closeTime: fields.closeTime.value || "",
              timezone: fields.timezone.value,
              bufferMinutes: Number(fields.bufferMinutes.value),
              status: fields.status.value,
              operationDays: MANAGE_WEEKDAYS.filter((day) => dayBoxes[day].checked),
              carryForwardQueue: carry.box.checked,
              privateListing: priv.box.checked,
              queueFrozen: frozen.box.checked,
            }),
          });
          notice.textContent = "Settings saved.";
          notice.hidden = false;
        } catch (error) {
          showError(error.message);
        } finally {
          saveButton.disabled = false;
        }
      });

      manageAppendText(panel, "h3", "Listing photo");
      const photoWrap = document.createElement("div");
      photoWrap.className = "admin-manage-photo";
      const photoImg = document.createElement("img");
      photoImg.className = "admin-manage-photo-img";
      photoImg.alt = "";
      const photoEmpty = document.createElement("p");
      photoEmpty.textContent = "No photo yet.";
      const photoInput = document.createElement("input");
      photoInput.type = "file";
      photoInput.accept = "image/*";
      const photoActions = document.createElement("div");
      photoActions.className = "provider-share-actions";
      const uploadButton = document.createElement("button");
      uploadButton.type = "button";
      uploadButton.className = "button button-dark";
      uploadButton.textContent = "Upload new photo";
      const removePhotoButton = document.createElement("button");
      removePhotoButton.type = "button";
      removePhotoButton.className = "button button-outline";
      removePhotoButton.textContent = "Remove photo";
      photoActions.append(uploadButton, removePhotoButton);
      photoWrap.append(photoImg, photoEmpty, photoInput, photoActions);
      panel.append(photoWrap);
      const syncPhoto = () => {
        const hasPhoto = Boolean(provider.photoId);
        photoImg.hidden = !hasPhoto;
        if (hasPhoto) photoImg.src = `/media/providers/${provider.photoId}`;
        photoEmpty.hidden = hasPhoto;
        removePhotoButton.hidden = !hasPhoto;
      };
      syncPhoto();
      uploadButton.addEventListener("click", async () => {
        const file = photoInput.files?.[0];
        if (!file) {
          showError("Choose a photo file first.");
          return;
        }
        uploadButton.disabled = true;
        try {
          const formData = new FormData();
          formData.append("photo", file);
          const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
          const response = await fetch(`/api/admin/providers/${encodeURIComponent(providerId)}/photo`, {
            method: "POST",
            headers: csrfToken ? { "X-CSRF-Token": csrfToken } : {},
            body: formData,
          });
          const body = await response.json();
          if (!response.ok) throw new Error(body.error || `Request failed (${response.status}).`);
          provider.photoId = body.provider.photoId;
          photoInput.value = "";
          syncPhoto();
        } catch (error) {
          showError(error.message);
        } finally {
          uploadButton.disabled = false;
        }
      });
      removePhotoButton.addEventListener("click", async () => {
        if (!window.confirm("Remove this listing photo?")) return;
        removePhotoButton.disabled = true;
        try {
          await api(`/api/admin/providers/${encodeURIComponent(providerId)}/photo`, { method: "DELETE" });
          provider.photoId = null;
          syncPhoto();
        } catch (error) {
          showError(error.message);
        } finally {
          removePhotoButton.disabled = false;
        }
      });

      manageAppendText(panel, "h3", "Queue & visits");
      const filters = document.createElement("div");
      filters.className = "admin-visits-filters";
      const filterButtons = [];
      for (const [status, label] of [["all", "All"], ["active", "In queue"], ["completed", "Completed"], ["dequeued", "Dequeued"]]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "queue-filter" + (status === "all" ? " is-selected" : "");
        button.textContent = label;
        button.addEventListener("click", () => {
          filterButtons.forEach((item) => item.classList.toggle("is-selected", item === button));
          loadAdminVisits(panel, providerId, status);
        });
        filterButtons.push(button);
        filters.append(button);
      }
      const list = document.createElement("div");
      list.className = "admin-visits-list";
      list.dataset.adminVisitsList = "";
      panel.append(filters, list);
    }
    const approvalFilterButtons = [...adminDashboard.querySelectorAll("[data-approval-filter]")];
    const approvalFilterEmpty = adminDashboard.querySelector("[data-approval-filter-empty]");
    let currentApprovalFilter = "pending";
    try {
      currentApprovalFilter = window.localStorage.getItem("smartqueue.adminApprovalFilter") || "pending";
    } catch (error) {
      /* storage unavailable; fall back to the default filter */
    }
    function applyApprovalFilter(name) {
      currentApprovalFilter = name;
      try {
        window.localStorage.setItem("smartqueue.adminApprovalFilter", name);
      } catch (error) {
        /* storage unavailable; the filter still applies to this view */
      }
      approvalFilterButtons.forEach((button) => button.classList.toggle("is-selected", button.dataset.approvalFilter === name));
      let visible = 0;
      adminDashboard.querySelectorAll("[data-approval-status]").forEach((row) => {
        const show = name === "all" || row.dataset.approvalStatus === name;
        row.hidden = !show;
        if (show) visible += 1;
      });
      if (approvalFilterEmpty) approvalFilterEmpty.hidden = visible !== 0;
    }
    approvalFilterButtons.forEach((button) => {
      button.addEventListener("click", () => applyApprovalFilter(button.dataset.approvalFilter));
    });
    if (approvalFilterButtons.length) applyApprovalFilter(currentApprovalFilter);
    adminDashboard.querySelectorAll("[data-admin-manage]").forEach((button) => {
      button.addEventListener("click", async () => {
        const row = button.closest("[data-admin-provider-id]");
        const panel = row.querySelector("[data-admin-manage-panel]");
        const opening = panel.hidden;
        panel.hidden = !opening;
        button.setAttribute("aria-expanded", String(opening));
        button.textContent = opening ? "Close" : "Manage";
        if (!opening || panel.dataset.loaded) return;
        panel.dataset.loaded = "true";
        manageAppendText(panel, "p", "Loading…");
        try {
          const data = await api(`/api/admin/providers/${encodeURIComponent(row.dataset.adminProviderId)}`);
          panel.innerHTML = "";
          buildAdminManagePanel(panel, data.provider);
          loadAdminVisits(panel, row.dataset.adminProviderId, "all");
        } catch (error) {
          showError(error.message);
        }
      });
    });
    adminDashboard.addEventListener("click", async (event) => {
      const deleteButton = event.target.closest(".admin-provider-delete");
      if (deleteButton) {
        const row = deleteButton.closest("[data-admin-provider-id]");
        const providerName = row.querySelector(".customer-cell strong")?.textContent || "this provider";
        if (!window.confirm(`Delete ${providerName} permanently? This removes the listing, its queue history, reviews and photos. This cannot be undone.`)) return;
        deleteButton.disabled = true;
        try {
          await api(`/api/admin/providers/${encodeURIComponent(row.dataset.adminProviderId)}`, { method: "DELETE" });
          row.remove();
          applyApprovalFilter(currentApprovalFilter);
        } catch (error) {
          deleteButton.disabled = false;
          showError(error.message);
        }
        return;
      }
      const approvalButton = event.target.closest(".admin-approval-action");
      if (approvalButton) {
        const row = approvalButton.closest("[data-admin-provider-id]");
        const note = row.querySelector("[data-review-note]").value;
        approvalButton.disabled = true;
        try {
          await api(`/api/admin/providers/${encodeURIComponent(row.dataset.adminProviderId)}/approval`, {
            method: "PATCH",
            body: JSON.stringify({ action: approvalButton.dataset.action, note }),
          });
          window.location.reload();
        } catch (error) {
          approvalButton.disabled = false;
          showError(error.message);
        }
      }
    });
  }

  document.querySelector("#request-provider-review")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const providerId = document.querySelector(".dashboard-page[data-provider-id]")?.dataset.providerId;
    if (!providerId) return;
    button.disabled = true;
    try {
      await api(`/api/providers/${encodeURIComponent(providerId)}/request-review`, { method: "POST" });
      window.location.reload();
    } catch (error) {
      button.disabled = false;
      showError(error.message);
    }
  });

  // Country/state pickers: the markup groups states by country, but the
  // live select is rebuilt to contain only the chosen country's states.
  // (Disabling/hiding the other country's optgroup left every state greyed
  // out until a country was picked, left a stale state showing after a
  // country switch, and does not refresh reliably in mobile pickers.)
  document.querySelectorAll("[data-country-select]").forEach((countrySelect) => {
    const form = countrySelect.closest("form");
    const postalInput = form?.querySelector("[data-postal-input]");
    const syncPostal = () => {
      if (!postalInput) return;
      if (countrySelect.value === "India") {
        postalInput.maxLength = 6;
        postalInput.placeholder = "e.g. 845438";
      } else if (countrySelect.value === "USA") {
        postalInput.maxLength = 5;
        postalInput.placeholder = "e.g. 98506";
      } else {
        postalInput.maxLength = 6;
        postalInput.placeholder = "ZIP / PIN code";
      }
    };
    countrySelect.addEventListener("change", syncPostal);
    syncPostal();
    const stateSelect = form?.querySelector("[data-state-select]");
    if (!stateSelect) return;
    const statesByCountry = {};
    stateSelect.querySelectorAll("optgroup").forEach((group) => {
      statesByCountry[group.dataset.countryGroup] = Array.from(group.querySelectorAll("option"), (option) => option.value);
    });
    const syncStates = () => {
      const country = countrySelect.value;
      const states = statesByCountry[country] || [];
      const keep = states.includes(stateSelect.value) ? stateSelect.value : "";
      stateSelect.innerHTML = "";
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = country ? "Choose a state" : "Choose a country first";
      stateSelect.append(placeholder);
      for (const state of states) {
        const option = document.createElement("option");
        option.value = state;
        option.textContent = state;
        stateSelect.append(option);
      }
      stateSelect.value = keep;
      stateSelect.disabled = !country;
    };
    countrySelect.addEventListener("change", syncStates);
    syncStates();
  });

  const providerFields = document.querySelector("#provider-fields");
  if (providerFields) {
    const providerInputs = [...providerFields.querySelectorAll("input, select")];
    const accountTypeCards = [...document.querySelectorAll(".account-type-card")];
    document.querySelectorAll('input[name="role"]').forEach((input) => {
      input.addEventListener("change", () => {
        const isProvider = input.value === "provider" && input.checked;
        providerFields.hidden = !isProvider;
        providerInputs.forEach((field) => {
          field.disabled = !isProvider;
          field.required = isProvider && field.id !== "services";
        });
        accountTypeCards.forEach((card) => {
          card.classList.toggle("selected", card.querySelector('input[name="role"]').checked);
        });
      });
    });
    document.querySelector('input[name="role"]:checked')?.dispatchEvent(new Event("change"));
  }

  const photoInput = document.querySelector("#photo");
  if (photoInput) {
    const preview = document.querySelector("#photo-preview");
    const previewImage = document.querySelector("#photo-preview-image");
    const previewCaption = document.querySelector("#photo-preview-caption");
    const photoLabel = document.querySelector("#photo-label");
    const updatePhotoLabel = () => {
      photoLabel.firstChild.textContent = document.querySelector('input[name="role"]:checked')?.value === "provider"
        ? "Business photo "
        : "Profile photo ";
    };
    document.querySelectorAll('input[name="role"]').forEach((input) => {
      input.addEventListener("change", updatePhotoLabel);
    });
    updatePhotoLabel();
    photoInput.addEventListener("change", () => {
      const file = photoInput.files[0];
      if (!file) {
        preview.hidden = true;
        previewImage.removeAttribute("src");
        return;
      }
      if (previewImage.dataset.objectUrl) URL.revokeObjectURL(previewImage.dataset.objectUrl);
      const objectUrl = URL.createObjectURL(file);
      previewImage.dataset.objectUrl = objectUrl;
      previewImage.src = objectUrl;
      previewCaption.textContent = file.name;
      preview.hidden = false;
    });
  }
})();
