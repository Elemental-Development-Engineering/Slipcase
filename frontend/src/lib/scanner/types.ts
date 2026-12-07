/** Scanner abstraction (M3-01). Every input path converges on one `ScanResult`. */

export type ScanSource = "camera" | "photo" | "typed";

/** Matches the resolve request in api-contract section 9 (add-on digits never go in `raw_code`). */
export interface ScanResult {
  raw_code: string;
  /** Upper-case contract name (EAN_13, EAN_8, UPC_A, UPC_E), or null when unknown (typed entry). */
  symbology: string | null;
  addon: string | null;
  source: ScanSource;
}

export interface Hit {
  rawValue: string;
  /** BarcodeDetector naming, e.g. "ean_13". */
  format: string;
}

/** A still-frame decoder. Frames are decoded on-device and never transmitted. */
export interface Decoder {
  readonly label: string;
  readonly native: boolean;
  decode(source: ImageBitmapSource): Promise<Hit[]>;
}

/** Formats the inventory cares about (BarcodeDetector naming). No QR etc. (ADR-0012). */
export const FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e"] as const;

export function hitToResult(hit: Hit, source: ScanSource): ScanResult {
  return { raw_code: hit.rawValue, symbology: hit.format.toUpperCase(), addon: null, source };
}

export type CameraErrorKind = "permission_denied" | "no_camera" | "in_use" | "unsatisfiable" | "insecure" | "unknown";

export function cameraErrorMessage(kind: CameraErrorKind): string {
  switch (kind) {
    case "permission_denied":
      return "Camera access was denied. Allow the camera for this site in your browser settings, or use a photo or type the code instead.";
    case "no_camera":
      return "No camera was found on this device. Take a photo of the barcode or type the code instead.";
    case "in_use":
      return "The camera could not be started, probably because another app is using it. Close other apps that use the camera and try again, or use a photo or type the code.";
    case "unsatisfiable":
      return "This device has no camera that meets the scanner's requirements. Use a photo or type the code instead.";
    case "insecure":
      return "Live scanning needs a secure (HTTPS) connection. Take a photo of the barcode or type the code instead.";
    default:
      return "The camera could not be started. Use a photo or type the code instead.";
  }
}

export class CameraError extends Error {
  readonly kind: CameraErrorKind;
  constructor(kind: CameraErrorKind, cause?: unknown) {
    super(cameraErrorMessage(kind));
    this.name = "CameraError";
    this.kind = kind;
    this.cause = cause;
  }
}

/** Map a getUserMedia failure onto a typed `CameraError`. */
export function classifyCameraError(e: unknown): CameraError {
  if (e instanceof CameraError) return e;
  const name = (e as { name?: string } | null)?.name;
  switch (name) {
    case "NotAllowedError":
    case "SecurityError":
      return new CameraError("permission_denied", e);
    case "NotFoundError":
    case "DevicesNotFoundError":
      return new CameraError("no_camera", e);
    case "NotReadableError":
    case "TrackStartError":
    case "AbortError":
      return new CameraError("in_use", e);
    case "OverconstrainedError":
    case "ConstraintNotSatisfiedError":
      return new CameraError("unsatisfiable", e);
    default:
      return new CameraError("unknown", e);
  }
}

export interface BarcodeScanner {
  /** Begin detection; `onResult` fires once per stable code, then detection pauses until `continue()`. */
  start(onResult: (r: ScanResult) => void): Promise<void>;
  pause(): void;
  resume(): Promise<void>;
  /** Re-arm detection after a result was handled. */
  continue(): void;
  stop(): void;
  supportsTorch(): boolean;
  setTorch(enabled: boolean): Promise<void>;
}
