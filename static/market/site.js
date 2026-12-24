"use strict";

const allowedListingMediaTypes = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
  "video/mp4",
  "video/webm",
]);
const allowedDocumentMediaTypes = new Set([
  "application/pdf",
  "image/jpeg",
  "image/png",
  "image/webp",
]);
const maxImageBytes = 5 * 1024 * 1024;
const maxVideoBytes = 50 * 1024 * 1024;
const maxDocumentBytes = 10 * 1024 * 1024;
const maxProfilePhotoBytes = 5 * 1024 * 1024;
const activeUploads = new WeakMap();
const uploadedMediaByComponent = new WeakMap();

function initializeNavigationMenu() {
  const toggle = document.querySelector("[data-menu-toggle]");
  const menu = document.getElementById("site-menu");
  const overlay = document.querySelector("[data-menu-overlay]");
  if (!toggle || !menu || !overlay) return;

  let closeTimer;
  const focusableElements = () => [
    toggle,
    ...menu.querySelectorAll(
      'a[href], button:not([disabled]), select:not([disabled]), input:not([type="hidden"]):not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    ),
  ].filter((element) => !element.hidden && element.getAttribute("aria-hidden") !== "true");
  const setOpen = (open, restoreFocus = true) => {
    window.clearTimeout(closeTimer);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute(
      "aria-label",
      open ? toggle.dataset.closeLabel : toggle.dataset.openLabel,
    );

    if (open) {
      menu.hidden = false;
      overlay.hidden = false;
      menu.inert = false;
      menu.setAttribute("aria-hidden", "false");
      document.body.classList.add("menu-open");
      requestAnimationFrame(() => {
        menu.classList.add("is-open");
        overlay.classList.add("is-open");
        const firstItem = menu.querySelector(
          'a[href], button:not([disabled]), select:not([disabled]), input:not([disabled]), textarea:not([disabled])',
        );
        firstItem?.focus();
      });
      return;
    }

    menu.classList.remove("is-open");
    overlay.classList.remove("is-open");
    menu.inert = true;
    menu.setAttribute("aria-hidden", "true");
    document.body.classList.remove("menu-open");
    if (restoreFocus) toggle.focus();
    const delay = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 280;
    closeTimer = window.setTimeout(() => {
      if (toggle.getAttribute("aria-expanded") === "false") {
        menu.hidden = true;
        overlay.hidden = true;
      }
    }, delay);
  };

  toggle.addEventListener("click", () => {
    setOpen(toggle.getAttribute("aria-expanded") !== "true");
  });
  overlay.addEventListener("click", () => setOpen(false));
  menu.addEventListener("click", (event) => {
    if (event.target.closest("a[href]")) setOpen(false);
  });
  menu.querySelector(".language-form")?.addEventListener("submit", () => {
    setOpen(false, false);
  });
  document.addEventListener("keydown", (event) => {
    if (toggle.getAttribute("aria-expanded") !== "true") return;
    if (event.key === "Escape") {
      event.preventDefault();
      setOpen(false);
      return;
    }
    if (event.key !== "Tab") return;

    const items = focusableElements();
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
  document.addEventListener("focusin", (event) => {
    if (
      toggle.getAttribute("aria-expanded") === "true"
      && !menu.contains(event.target)
      && event.target !== toggle
    ) {
      (menu.querySelector('a[href], button:not([disabled]), select:not([disabled])') || toggle).focus();
    }
  });
}

initializeNavigationMenu();

function disableDocumentGatedActions() {
  if (!document.getElementById("document-gate-notice")) return;
  const createPaths = new Set([
    "/listings/new/",
    "/vehicles/new/",
    "/tractors/new/",
    "/equipment/new/",
    "/labs/tests/new/",
  ]);
  for (const link of document.querySelectorAll("a[href]")) {
    const target = new URL(link.href, window.location.href);
    if (!createPaths.has(target.pathname)) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.disabled = true;
    button.className = link.className;
    button.setAttribute("aria-describedby", "document-gate-notice");
    button.innerHTML = link.innerHTML;
    link.replaceWith(button);
  }
}

disableDocumentGatedActions();

function csrfToken(form) {
  return form.querySelector("[name=csrfmiddlewaretoken]")?.value
    || document.querySelector("[name=csrfmiddlewaretoken]")?.value
    || "";
}

function showStatus(element, message, isError = false) {
  if (!element) return;
  element.textContent = message;
  element.classList.toggle("status-error", isError);
}

function validateFile(file, acceptedTypes, status, maxBytes) {
  if (!file) {
    showStatus(status, gettext("Choose a file first."), true);
    return false;
  }
  const fileLimit = maxBytes || (
    file.type.startsWith("video/") ? maxVideoBytes
      : file.type.startsWith("image/") ? maxImageBytes
        : maxDocumentBytes
  );
  if (!acceptedTypes.has(file.type) || file.size <= 0 || file.size > fileLimit) {
    showStatus(status, gettext("Choose a supported file within its size limit."), true);
    return false;
  }
  return true;
}

async function requestUploadSignature(endpoint, form, role = "", extra = {}) {
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "X-CSRFToken": csrfToken(form),
      "X-Requested-With": "XMLHttpRequest",
    },
    body: new URLSearchParams({ ...(role ? { role } : {}), ...extra }),
    credentials: "same-origin",
  });
  const signature = await response.json();
  if (!response.ok) {
    throw new Error(signature.error || gettext("Could not prepare the media upload."));
  }
  return signature;
}

function uploadToCloudinary(file, signature, onProgress = () => {}, ownerForm = null) {
  const formData = new FormData();
  Object.entries(signature)
    .filter(([key]) => ![
      "cloud_name", "resource_type", "max_file_bytes", "expires_at",
    ].includes(key))
    .forEach(([key, value]) => formData.append(key, value));
  formData.append("file", file);
  const resourceType = file.type.startsWith("video/") ? "video"
    : file.type === "application/pdf" ? "raw" : "image";
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const form = ownerForm || document.activeElement?.closest("form")
      || document.querySelector("[data-shared-media-upload]")?.closest("form");
    if (form) activeUploads.set(form, xhr);
    xhr.open(
      "POST",
      `https://api.cloudinary.com/v1_1/${encodeURIComponent(signature.cloud_name)}/${resourceType}/upload`,
    );
    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) onProgress(Math.round((event.loaded / event.total) * 100));
    });
    xhr.addEventListener("load", () => {
      if (form) activeUploads.delete(form);
      let result = {};
      try {
        result = JSON.parse(xhr.responseText);
      } catch {
        reject(new Error(gettext("Cloudinary returned an unreadable response.")));
        return;
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(new Error(result.error?.message || gettext("Cloudinary rejected the upload.")));
        return;
      }
      resolve(result);
    });
    xhr.addEventListener("error", () => {
      if (form) activeUploads.delete(form);
      reject(new Error(gettext("Network error during upload. Check your connection and retry.")));
    });
    xhr.addEventListener("abort", () => {
      if (form) activeUploads.delete(form);
      reject(new Error(gettext("Upload cancelled. You can retry when ready.")));
    });
    xhr.send(formData);
  });
}

function setBusy(button, busy) {
  button.disabled = busy;
  button.setAttribute("aria-busy", String(busy));
}

function mediaUploadState(component) {
  if (uploadedMediaByComponent.has(component)) return uploadedMediaByComponent.get(component);
  const mode = component.dataset.mediaMode;
  const state = { assets: [], uploaded: new Set() };
  if (mode === "listing") {
    try {
      state.assets = JSON.parse(component.querySelector("[data-media-assets]")?.value || "[]");
      if (!Array.isArray(state.assets)) throw new Error("invalid media array");
    } catch {
      state.assets = [];
    }
  } else if (mode === "single-url") {
    const target = component.closest("form")?.querySelector(`[name="${component.dataset.targetField}"]`);
    if (target?.value) state.assets.push({ secure_url: target.value, resource_type: "image" });
  } else {
    const photosField = component.closest("form")?.querySelector('[name="photos"]');
    const videoField = component.closest("form")?.querySelector('[name="video_url"]');
    try {
      const photos = photosField?.value ? JSON.parse(photosField.value) : [];
      if (Array.isArray(photos)) {
        state.assets.push(...photos.map((photo) => (
          typeof photo === "string" ? { secure_url: photo, resource_type: "image" } : photo
        )));
      }
    } catch {
      state.assets = [];
    }
    if (videoField?.value) {
      state.assets.push({ secure_url: videoField.value, resource_type: "video" });
    }
  }
  uploadedMediaByComponent.set(component, state);
  renderMediaPreview(component, state.assets);
  return state;
}

function renderMediaPreview(component, assets) {
  const preview = component.querySelector("[data-media-preview]");
  if (!preview) return;
  preview.replaceChildren();
  assets.forEach((asset, index) => {
    if (!asset?.secure_url) return;
    const card = document.createElement("figure");
    card.className = "media-upload-item";
    if (asset.resource_type === "video") {
      const video = document.createElement("video");
      video.controls = true;
      video.preload = "metadata";
      video.poster = asset.poster_url || asset.secure_url
        .replace("/video/upload/", "/video/upload/so_0/")
        .replace(/\.[^/.]+$/, ".jpg");
      video.src = asset.secure_url;
      card.append(video);
    } else {
      const image = document.createElement("img");
      image.loading = "lazy";
      image.alt = gettext("Uploaded media preview");
      image.src = asset.secure_url.replace(
        "/image/upload/",
        "/image/upload/f_auto,q_auto,w_480,c_limit/",
      );
      card.append(image);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "button button-small button-outline";
    remove.dataset.removeMediaIndex = String(index);
    remove.textContent = gettext("Remove");
    card.append(remove);
    preview.append(card);
  });
}

function persistMediaUploadState(component, state) {
  const mode = component.dataset.mediaMode;
  const form = component.closest("form");
  if (mode === "listing") {
    component.querySelector("[data-media-assets]").value = JSON.stringify(state.assets);
  } else if (mode === "single-url") {
    const target = form?.querySelector(`[name="${component.dataset.targetField}"]`);
    if (target) target.value = state.assets.find((asset) => asset.resource_type === "image")?.secure_url || "";
  } else {
    const photosField = form?.querySelector('[name="photos"]');
    const videoField = form?.querySelector('[name="video_url"]');
    if (photosField) {
      photosField.value = JSON.stringify(
        state.assets.filter((asset) => asset.resource_type === "image").map((asset) => asset.secure_url),
      );
    }
    if (videoField) {
      videoField.value = state.assets.find((asset) => asset.resource_type === "video")?.secure_url || "";
    }
  }
  renderMediaPreview(component, state.assets);
}

function showUploadRetry(button, status) {
  if (!status || !button) return;
  let retry = status.parentElement.querySelector("[data-upload-retry]");
  if (!retry) {
    retry = document.createElement("button");
    retry.type = "button";
    retry.className = "button button-small button-outline";
    retry.dataset.uploadRetry = "";
    retry.textContent = gettext("Retry upload");
    status.insertAdjacentElement("afterend", retry);
  }
  retry.onclick = () => button.click();
}

async function handleSharedMediaUpload(button) {
  const component = button.closest("[data-shared-media-upload]");
  const form = component?.closest("form");
  const status = component?.querySelector("[data-upload-status]");
  const progress = component?.querySelector("[data-upload-progress]");
  const imageInput = component?.querySelector("[data-media-images]");
  const videoInput = component?.querySelector("[data-media-video]");
  if (!component || !form || !imageInput) return;
  const state = mediaUploadState(component);
  const files = [
    ...Array.from(imageInput.files || []),
    ...Array.from(videoInput?.files || []),
  ];
  if (!files.length) {
    showStatus(status, gettext("Choose a photo or video first."), true);
    return;
  }
  const imageCount = state.assets.filter((asset) => asset.resource_type === "image").length
    + files.filter((file) => file.type.startsWith("image/") && !state.uploaded.has(file)).length;
  const videoCount = state.assets.filter((asset) => asset.resource_type === "video").length
    + files.filter((file) => file.type.startsWith("video/") && !state.uploaded.has(file)).length;
  if (
    imageCount > Number(component.dataset.imagesLimit || 5)
    || videoCount > (component.dataset.allowVideo === "true" || component.dataset.mediaMode === "listing" ? 1 : 0)
  ) {
    showStatus(status, gettext("The selected files exceed the photo or video limit."), true);
    return;
  }
  for (const file of files) {
    const acceptedTypes = file.type.startsWith("video/")
      ? new Set(["video/mp4", "video/webm"])
      : new Set(["image/jpeg", "image/png", "image/webp"]);
    if (!validateFile(file, acceptedTypes, status)) return;
  }

  const retryButton = status?.parentElement.querySelector("[data-upload-retry]");
  retryButton?.remove();
  const cancel = component.querySelector("[data-upload-cancel]");
  setBusy(button, true);
  if (progress) {
    progress.hidden = false;
    progress.value = 0;
  }
  if (cancel) cancel.hidden = false;
  try {
    for (const file of files) {
      if (state.uploaded.has(file)) continue;
      const kind = file.type.startsWith("video/") ? "video" : "image";
      const isListing = component.dataset.mediaMode === "listing";
      const extra = isListing ? {
        kind,
        ...(component.dataset.listingId ? { listing_id: component.dataset.listingId } : {}),
      } : {};
      showStatus(status, gettext("Preparing a secure upload…"));
      const signature = await requestUploadSignature(
        component.dataset.signatureUrl,
        form,
        component.dataset.registrationRole || "",
        extra,
      );
      if (signature.expires_at && Date.now() >= signature.expires_at * 1000) {
        throw new Error(gettext("The secure upload expired. Retry to get a new signature."));
      }
      const result = await uploadToCloudinary(file, signature, (percent) => {
        if (progress) progress.value = percent;
      }, form);
      if (
        result.resource_type !== kind
        || !result.public_id
        || !result.secure_url
      ) {
        throw new Error(gettext("Cloudinary returned an invalid media result."));
      }
      const asset = {
        public_id: result.public_id,
        secure_url: result.secure_url,
        resource_type: result.resource_type,
        format: result.format,
        bytes: result.bytes,
        width: result.width,
        height: result.height,
      };
      if (kind === "video") {
        asset.poster_url = result.secure_url
          .replace("/video/upload/", "/video/upload/so_0/")
          .replace(/\.[^/.]+$/, ".jpg");
      }
      if (component.dataset.mediaMode === "single-url") state.assets = [asset];
      else state.assets.push(asset);
      state.uploaded.add(file);
      persistMediaUploadState(component, state);
    }
    imageInput.value = "";
    if (videoInput) videoInput.value = "";
    state.uploaded.clear();
    showStatus(status, gettext("Upload complete. Save the form to submit the media for approval."));
  } catch (error) {
    showStatus(status, error.message || gettext("Upload failed. Check your connection and retry."), true);
    showUploadRetry(button, status);
  } finally {
    setBusy(button, false);
    if (cancel) cancel.hidden = true;
    if (progress) {
      progress.value = 0;
      progress.hidden = true;
    }
  }
}

function removeMediaItem(button) {
  const component = button.closest("[data-shared-media-upload]");
  if (!component) return;
  const state = mediaUploadState(component);
  const index = Number(button.dataset.removeMediaIndex);
  if (!Number.isInteger(index) || index < 0 || index >= state.assets.length) return;
  state.assets.splice(index, 1);
  persistMediaUploadState(component, state);
  showStatus(component.querySelector("[data-upload-status]"), gettext("Media removed. Save to apply the change."));
}

async function handleDealerLogoUpload(button) {
  const form = button.closest("form");
  const fileInput = form?.querySelector("[data-dealer-logo-file]");
  const status = form?.querySelector("[data-upload-status]");
  const file = fileInput?.files[0];
  if (!form || !fileInput || !validateFile(file, new Set(["image/jpeg", "image/png", "image/webp"]), status)) return;

  setBusy(button, true);
  showStatus(status, gettext("Preparing secure logo upload…"));
  try {
    const signature = await requestUploadSignature(button.dataset.signatureUrl, form);
    const asset = await uploadToCloudinary(file, signature);
    if (asset.resource_type !== "image") throw new Error(gettext("Choose an image file for the dealership logo."));
    form.querySelector("[name=company_logo_url]").value = asset.secure_url;
    fileInput.value = "";
    showStatus(status, gettext("Logo uploaded. Save your profile to display it."));
  } catch (error) {
    showStatus(status, error.message || gettext("Logo upload failed. Check your connection and Cloudinary setup."), true);
  } finally {
    setBusy(button, false);
  }
}

async function handleProfilePhotoUpload(button) {
  const form = button.closest("form");
  const fileInput = form?.querySelector("[data-profile-photo-file]");
  const status = form?.querySelector("[data-upload-status]");
  const file = fileInput?.files[0];
  if (!form || !fileInput || !file) {
    showStatus(status, gettext("Choose a profile photo first."), true);
    return;
  }
  if (!new Set(["image/jpeg", "image/png", "image/webp"]).has(file.type) || file.size > maxProfilePhotoBytes) {
    showStatus(status, gettext("Choose a JPEG, PNG or WebP image under 5 MB."), true);
    return;
  }

  setBusy(button, true);
  showStatus(status, gettext("Preparing a secure image upload…"));
  try {
    const signature = await requestUploadSignature(
      button.dataset.signatureUrl,
      form,
      button.dataset.registrationRole || "",
    );
    const asset = await uploadToCloudinary(file, signature);
    if (asset.resource_type !== "image") throw new Error(gettext("Choose an image file for your profile photo."));
    form.querySelector(`[name="${button.dataset.fieldName || "profile_photo_url"}"]`).value = asset.secure_url;
    fileInput.value = "";
    showStatus(status, gettext("Profile photo uploaded. Save or submit the form to use it."));
  } catch (error) {
    showStatus(status, error.message || gettext("Photo upload failed. Check your connection and Cloudinary setup."), true);
  } finally {
    setBusy(button, false);
  }
}

async function handleDocumentUpload(button) {
  const form = button.closest("form");
  const fileInput = form?.querySelector(button.dataset.fileInput || "[data-document-file]");
  const status = form?.querySelector("[data-upload-status]");
  const file = fileInput?.files[0];
  const acceptedTypes = fileInput?.accept === "application/pdf"
    ? new Set(["application/pdf"])
    : allowedDocumentMediaTypes;
  if (!form || !fileInput || !validateFile(file, acceptedTypes, status)) return;
  if (button.hasAttribute("data-submit-after-upload") && !form.reportValidity()) return;

  setBusy(button, true);
  showStatus(status, gettext("Preparing a private upload…"));
  try {
    const signature = await requestUploadSignature(
      button.dataset.signatureUrl,
      form,
      button.dataset.registrationRole || "",
    );
    const asset = await uploadToCloudinary(file, signature);
    form.querySelector(`[name="${button.dataset.publicIdField || "public_id"}"]`).value = asset.public_id;
    const resourceTypeField = button.dataset.resourceTypeField || "resource_type";
    const resourceTypeInput = form.querySelector(`[name="${resourceTypeField}"]`);
    if (resourceTypeInput) resourceTypeInput.value = asset.resource_type;
    form.querySelector(`[name="${button.dataset.fileFormatField || "file_format"}"]`).value = asset.format;
    if (button.hasAttribute("data-submit-after-upload")) {
      showStatus(status, gettext("Private upload complete. Submitting it for review…"));
      form.requestSubmit();
    } else {
      showStatus(status, gettext("Private upload complete. Submit this document for review."));
    }
  } catch (error) {
    showStatus(status, error.message || gettext("Upload failed. Check your connection and Cloudinary setup."), true);
  } finally {
    setBusy(button, false);
  }
}

function handleRazorpayCheckout(button) {
  const status = document.querySelector("[data-payment-status]");
  if (typeof window.Razorpay !== "function") {
    showStatus(status, gettext("Secure checkout did not load. Check your connection and try again."), true);
    return;
  }
  const form = document.getElementById("verify-payment");
  const checkout = new window.Razorpay({
    key: button.dataset.key,
    amount: button.dataset.amount,
    currency: "INR",
    name: "InnovateFarmEasy360",
    description: button.dataset.description,
    order_id: button.dataset.orderId,
    handler(response) {
      form.elements.razorpay_order_id.value = response.razorpay_order_id;
      form.elements.razorpay_payment_id.value = response.razorpay_payment_id;
      form.elements.razorpay_signature.value = response.razorpay_signature;
      form.requestSubmit();
    },
    modal: {
      ondismiss() {
        showStatus(status, gettext("Checkout closed. You can try again or review the order from your dashboard."));
      },
    },
  });
  checkout.on("payment.failed", (response) => {
    showStatus(status, response.error?.description || gettext("Payment failed. Please try again."), true);
  });
  checkout.open();
}

document.addEventListener("click", (event) => {
  const removeButton = event.target.closest("[data-remove-media-index]");
  if (removeButton) {
    removeMediaItem(removeButton);
    return;
  }
  const cancelButton = event.target.closest("[data-upload-cancel]");
  if (cancelButton) {
    const form = cancelButton.closest("form");
    activeUploads.get(form)?.abort();
    return;
  }
  const button = event.target.closest("[data-shared-media-upload-button], [data-cloudinary-document-upload], [data-dealer-logo-upload], [data-profile-photo-upload], [data-razorpay-checkout]");
  if (!button) return;
  if (button.hasAttribute("data-shared-media-upload-button")) {
    handleSharedMediaUpload(button);
  } else if (button.hasAttribute("data-cloudinary-document-upload")) {
    handleDocumentUpload(button);
  } else if (button.hasAttribute("data-dealer-logo-upload")) {
    handleDealerLogoUpload(button);
  } else if (button.hasAttribute("data-profile-photo-upload")) {
    handleProfilePhotoUpload(button);
  } else {
    handleRazorpayCheckout(button);
  }
});

function initializeMediaUploadComponents() {
  for (const component of document.querySelectorAll("[data-shared-media-upload]")) {
    mediaUploadState(component);
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeMediaUploadComponents, { once: true });
} else {
  initializeMediaUploadComponents();
}
