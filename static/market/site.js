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
    showStatus(status, "Choose a file first.", true);
    return false;
  }
  if (!acceptedTypes.has(file.type) || file.size > maxUploadBytes) {
    showStatus(status, "Choose a supported file under 10 MB.", true);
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
    throw new Error(signature.error || "Could not prepare the media upload.");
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
    throw new Error(result.error?.message || "Cloudinary rejected the upload.");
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
  showStatus(status, "Preparing a secure upload…");
  try {
    const signature = await requestUploadSignature(button.dataset.signatureUrl, form);
    const asset = await uploadToCloudinary(file, signature);
    form.querySelector("[name=image_url]").value = asset.secure_url;
    form.querySelector("[name=media_type]").value = asset.resource_type === "video" ? "video" : "image";
    showStatus(status, "Upload complete. Save the listing to attach this media.");
  } catch (error) {
    showStatus(status, error.message || "Upload failed. Check your connection and Cloudinary setup.", true);
  } finally {
    setBusy(button, false);
  }
}

async function handleDocumentUpload(button) {
  const form = button.closest("form");
  const fileInput = form?.querySelector("[data-document-file]");
  const status = form?.querySelector("[data-upload-status]");
  const file = fileInput?.files[0];
  if (!form || !fileInput || !validateFile(file, allowedDocumentMediaTypes, status)) return;

  setBusy(button, true);
  showStatus(status, "Preparing a private upload…");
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
    showStatus(status, "Private upload complete. Submit this document for review.");
  } catch (error) {
    showStatus(status, error.message || "Upload failed. Check your connection and Cloudinary setup.", true);
  } finally {
    setBusy(button, false);
  }
}

function handleRazorpayCheckout(button) {
  const status = document.querySelector("[data-payment-status]");
  if (typeof window.Razorpay !== "function") {
    showStatus(status, "Secure checkout did not load. Check your connection and try again.", true);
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
        showStatus(status, "Checkout closed. You can try again or review the order from your dashboard.");
      },
    },
  });
  checkout.on("payment.failed", (response) => {
    showStatus(status, response.error?.description || "Payment failed. Please try again.", true);
  });
  checkout.open();
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-cloudinary-listing-upload], [data-cloudinary-document-upload], [data-razorpay-checkout]");
  if (!button) return;
  if (button.hasAttribute("data-cloudinary-listing-upload")) {
    handleListingUpload(button);
  } else if (button.hasAttribute("data-cloudinary-document-upload")) {
    handleDocumentUpload(button);
  } else {
    handleRazorpayCheckout(button);
  }
});
