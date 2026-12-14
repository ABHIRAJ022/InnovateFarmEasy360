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
const maxUploadBytes = 10 * 1024 * 1024;
const maxProfilePhotoBytes = 5 * 1024 * 1024;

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

function validateFile(file, acceptedTypes, status) {
  if (!file) {
    showStatus(status, gettext("Choose a file first."), true);
    return false;
  }
  if (!acceptedTypes.has(file.type) || file.size > maxUploadBytes) {
    showStatus(status, gettext("Choose a supported file under 10 MB."), true);
    return false;
  }
  return true;
}

async function requestUploadSignature(endpoint, form, role = "") {
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      "X-CSRFToken": csrfToken(form),
      "X-Requested-With": "XMLHttpRequest",
    },
    body: role ? new URLSearchParams({ role }) : undefined,
    credentials: "same-origin",
  });
  const signature = await response.json();
  if (!response.ok) {
    throw new Error(signature.error || gettext("Could not prepare the media upload."));
  }
  return signature;
}

async function uploadToCloudinary(file, signature) {
  const formData = new FormData();
  Object.entries(signature)
    .filter(([key]) => key !== "cloud_name")
    .forEach(([key, value]) => formData.append(key, value));
  formData.append("file", file);

  const response = await fetch(
    `https://api.cloudinary.com/v1_1/${encodeURIComponent(signature.cloud_name)}/auto/upload`,
    { method: "POST", body: formData },
  );
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error?.message || gettext("Cloudinary rejected the upload."));
  }
  return result;
}

function setBusy(button, busy) {
  button.disabled = busy;
  button.setAttribute("aria-busy", String(busy));
}

async function handleListingUpload(button) {
  const form = button.closest("form");
  const fileInput = form?.querySelector("[data-listing-media-file]");
  const status = form?.querySelector("[data-upload-status]");
  const file = fileInput?.files[0];
  if (!form || !fileInput || !validateFile(file, allowedListingMediaTypes, status)) return;

  setBusy(button, true);
  showStatus(status, gettext("Preparing a secure upload…"));
  try {
    const signature = await requestUploadSignature(button.dataset.signatureUrl, form);
    const asset = await uploadToCloudinary(file, signature);
    form.querySelector("[name=image_url]").value = asset.secure_url;
    form.querySelector("[name=media_type]").value = asset.resource_type === "video" ? "video" : "image";
    showStatus(status, gettext("Upload complete. Save the listing to attach this media."));
  } catch (error) {
    showStatus(status, error.message || gettext("Upload failed. Check your connection and Cloudinary setup."), true);
  } finally {
    setBusy(button, false);
  }
}

async function handleDealerGalleryUpload(button) {
  const form = button.closest("form");
  const fileInput = form?.querySelector("[data-dealer-media-file]");
  const status = form?.querySelector("[data-upload-status]");
  const files = Array.from(fileInput?.files || []);
  if (!form || !fileInput || !files.length) {
    showStatus(status, gettext("Choose at least one photo or video first."), true);
    return;
  }
  if (files.some((file) => !validateFile(file, allowedListingMediaTypes, status))) return;

  const photosField = form.querySelector("[name=photos]");
  const videoField = form.querySelector("[name=video_url]");
  if (!videoField && files.some((file) => file.type.startsWith("video/"))) {
    showStatus(status, gettext("Videos are supported only for tractor listings."), true);
    return;
  }
  let photos = [];
  try {
    photos = photosField?.value ? JSON.parse(photosField.value) : [];
  } catch {
    showStatus(status, gettext("The saved photo list is invalid. Reload this form and try again."), true);
    return;
  }
  if (!Array.isArray(photos) || photos.length + files.filter((file) => file.type.startsWith("image/")).length > 8) {
    showStatus(status, gettext("Upload no more than eight photos."), true);
    return;
  }
  if (!photosField) {
    showStatus(status, gettext("This listing form is missing its photo field."), true);
    return;
  }

  setBusy(button, true);
  showStatus(status, gettext("Preparing secure dealer media upload…"));
  try {
    const signature = await requestUploadSignature(button.dataset.signatureUrl, form);
    for (const file of files) {
      const asset = await uploadToCloudinary(file, signature);
      if (asset.resource_type === "video") {
        if (!videoField) throw new Error(gettext("Videos are supported only for tractor listings."));
        videoField.value = asset.secure_url;
      } else {
        photos.push(asset.secure_url);
      }
    }
    photosField.value = JSON.stringify(photos);
    fileInput.value = "";
    showStatus(status, gettext("Dealer media uploaded. Save the listing to submit it for review."));
  } catch (error) {
    showStatus(status, error.message || gettext("Upload failed. Check Cloudinary configuration and try again."), true);
  } finally {
    setBusy(button, false);
  }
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
  const button = event.target.closest("[data-cloudinary-listing-upload], [data-cloudinary-gallery-upload], [data-cloudinary-document-upload], [data-dealer-logo-upload], [data-profile-photo-upload], [data-razorpay-checkout]");
  if (!button) return;
  if (button.hasAttribute("data-cloudinary-listing-upload")) {
    handleListingUpload(button);
  } else if (button.hasAttribute("data-cloudinary-gallery-upload")) {
    handleDealerGalleryUpload(button);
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
