import { useEffect, useMemo, useRef, useState } from "react";
import { CameraScanner, classifyCameraError, loadDecoder, type CameraError, type ScanResult } from "@/lib/scanner";

export interface CameraState {
  /** "idle" until the decoder and camera are ready. */
  status: "starting" | "live" | "error";
  error: CameraError | null;
  paused: boolean;
  torchSupported: boolean;
  torchOn: boolean;
  canSwitch: boolean;
}

const INITIAL: CameraState = { status: "starting", error: null, paused: false, torchSupported: false, torchOn: false, canSwitch: false };

/**
 * Owns one CameraScanner for the lifetime of the Scan screen (mount to unmount / route change).
 * `enabled` false (insecure context, or the user chose a fallback) never touches getUserMedia.
 */
export function useCameraScanner(enabled: boolean, onResult: (r: ScanResult) => void) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const scannerRef = useRef<CameraScanner | null>(null);
  const onResultRef = useRef(onResult);
  const [state, setState] = useState<CameraState>(INITIAL);

  useEffect(() => {
    onResultRef.current = onResult;
  });

  const fail = useRef((e: unknown) => setState((s) => ({ ...s, status: "error", error: classifyCameraError(e) })));

  useEffect(() => {
    if (!enabled || !videoRef.current) return;
    let cancelled = false;
    let scanner: CameraScanner | null = null;
    const sync = () => {
      if (!scanner || cancelled) return;
      setState((s) => ({
        ...s,
        paused: scanner!.isPaused,
        torchSupported: scanner!.supportsTorch(),
        torchOn: scanner!.isTorchOn(),
        canSwitch: scanner!.canSwitchCamera,
      }));
    };
    setState(INITIAL);
    (async () => {
      try {
        const decoder = await loadDecoder();
        if (cancelled || !videoRef.current) return;
        scanner = new CameraScanner(videoRef.current, decoder, {
          onStateChange: sync,
          onError: (error) => !cancelled && fail.current(error),
        });
        scannerRef.current = scanner;
        await scanner.start((r) => onResultRef.current(r));
        if (!cancelled) setState((s) => ({ ...s, status: "live" }));
        sync();
      } catch (e) {
        if (!cancelled) setState((s) => ({ ...s, status: "error", error: classifyCameraError(e) }));
      }
    })();
    return () => {
      cancelled = true;
      scanner?.stop();
      scannerRef.current = null;
    };
  }, [enabled]);

  const actions = useMemo(
    () => ({
      continueScanning: () => scannerRef.current?.continue(),
      /** Typed or photo input owns the current item: the camera must not emit until `continueScanning`. */
      holdScanning: () => scannerRef.current?.hold(),
      togglePause: async () => {
        try {
          const s = scannerRef.current;
          if (!s) return;
          if (s.isPaused) await s.resume();
          else s.pause();
        } catch (e) {
          fail.current(e);
        }
      },
      toggleTorch: async () => {
        try {
          const s = scannerRef.current;
          if (s) await s.setTorch(!s.isTorchOn());
        } catch (e) {
          fail.current(e);
        }
      },
      switchCamera: async () => {
        try {
          await scannerRef.current?.switchCamera();
        } catch (e) {
          fail.current(e);
        }
      },
    }),
    [],
  );

  return { videoRef, state, actions };
}
