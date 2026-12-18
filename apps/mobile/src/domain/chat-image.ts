const uploadLimit = 8 * 1024 * 1024;
// Match the server's final dimensions without allocating a full-size canvas.
const maxEdge = 1600;

export async function prepareChatImage(file: File): Promise<File> {
  if (file.size <= uploadLimit) return file;

  const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  const canvas = document.createElement("canvas");
  try {
    const scale = Math.min(1, maxEdge / Math.max(bitmap.width, bitmap.height));
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Canvas unavailable");
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.imageSmoothingQuality = "high";
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  } finally {
    bitmap.close();
  }

  const jpeg = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
  if (!jpeg || jpeg.size === 0 || jpeg.size > uploadLimit) throw new Error("Image compression failed");
  return new File([jpeg], "image.jpg", { type: "image/jpeg" });
}
