for (const thumbnail of document.querySelectorAll(".library-thumbnail")) {
  const showLoadedImage = () => {
    if (thumbnail.naturalWidth) thumbnail.classList.add("is-loaded");
  };
  thumbnail.addEventListener("load", showLoadedImage, { once: true });
  if (thumbnail.complete) showLoadedImage();
}
