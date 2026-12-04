(() => {
  const controls = document.querySelectorAll("[data-native-webauthn]");
  const notice = document.querySelector("[data-native-error]");

  function showError(message) {
    if (!notice) return;
    notice.textContent = message;
    notice.hidden = false;
  }

  function fromBase64(value) {
    return Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/")), char => char.charCodeAt(0));
  }

  function toBase64(value) {
    return btoa(String.fromCharCode(...new Uint8Array(value))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function publicKeyOptions(options, registering) {
    const parse = registering ? PublicKeyCredential.parseCreationOptionsFromJSON : PublicKeyCredential.parseRequestOptionsFromJSON;
    if (parse) return parse.call(PublicKeyCredential, options);
    const id = entry => ({ ...entry, id: fromBase64(entry.id) });
    options.challenge = fromBase64(options.challenge);
    if (registering) {
      options.user.id = fromBase64(options.user.id);
      if (options.excludeCredentials) options.excludeCredentials = options.excludeCredentials.map(id);
    } else if (options.allowCredentials) {
      options.allowCredentials = options.allowCredentials.map(id);
    }
    return options;
  }

  function credentialJson(credential) {
    if (typeof credential.toJSON === "function") return credential.toJSON();
    const response = { clientDataJSON: toBase64(credential.response.clientDataJSON) };
    for (const key of ["attestationObject", "authenticatorData", "signature", "userHandle"]) {
      if (credential.response[key]) response[key] = toBase64(credential.response[key]);
    }
    if (credential.response.getTransports) response.transports = credential.response.getTransports();
    return { type: credential.type, id: credential.id, rawId: toBase64(credential.rawId), response };
  }

  async function post(path, payload) {
    const response = await fetch(path, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "Try again.");
    return body;
  }

  async function run(control) {
    const mode = control.dataset.nativeWebauthn;
    const registering = mode === "register";
    const submit = registering ? control.querySelector("button[type='submit']") : control;
    if (submit.disabled) return;
    submit.disabled = true;
    if (notice) notice.hidden = true;
    try {
      const csrf = control.dataset.csrf;
      const path = registering ? "/account/security/webauthn" : "/login/webauthn";
      const payload = registering
        ? { name: control.elements.name.value, kind: control.elements.kind.value, csrf }
        : { second_factor: mode === "second-factor", return_to: control.dataset.returnTo || "", csrf };
      const options = publicKeyOptions(await post(`${path}/options`, payload), registering);
      const credential = registering
        ? await navigator.credentials.create({ publicKey: options })
        : await navigator.credentials.get({ publicKey: options });
      if (!credential) throw new Error("No authenticator response. Try again.");
      const result = await post(`${path}/confirm`, { csrf, credential: credentialJson(credential) });
      const target = new URL(result.location, location.origin);
      if (target.origin !== location.origin) throw new Error("Unexpected sign-in destination.");
      location.assign(target);
    } catch (error) {
      showError(error instanceof DOMException
        ? "The authenticator was unavailable or the request was canceled. Try again."
        : (error.message || "The authenticator could not be used."));
    } finally {
      submit.disabled = false;
    }
  }

  if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) {
    controls.forEach(control => { control.hidden = true; });
    if (controls.length) showError("This browser or connection does not support passkeys. Use another sign-in method.");
    return;
  }

  controls.forEach(control => {
    const eventName = control.dataset.nativeWebauthn === "register" ? "submit" : "click";
    control.addEventListener(eventName, event => {
      event.preventDefault();
      run(control);
    });
  });
})();
