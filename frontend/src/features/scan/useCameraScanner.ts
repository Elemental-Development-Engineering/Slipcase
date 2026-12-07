import { useEffect, useMemo, useReducer, useRef } from "react";
import { CameraScanner, classifyCameraError, loadDecoder, type ScanResult } from "@/lib/scanner";
import type { CameraState } from "@/lib/scanner/camera";

type Snapshot = CameraState & { torchSupported: boolean; torchOn: boolean; canSwitch: boolean };
const initial: Snapshot = { status: "idle", torchSupported: false, torchOn: false, canSwitch: false };

export function useCameraScanner(enabled: boolean, onResult: (r: ScanResult) => void) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const scannerRef = useRef<CameraScanner | null>(null);
  const held = useRef(false);
  const onResultRef = useRef(onResult);
  const [state, sync] = useReducer((_: Snapshot, snapshot: Snapshot) => snapshot, initial);
  useEffect(() => { onResultRef.current = onResult; }, [onResult]);

  useEffect(() => {
    const video = videoRef.current;
    if (!enabled || !video) return;
    let disposed = false;
    async function start(video: HTMLVideoElement) {
      try {
        const decoder = await loadDecoder();
        if (disposed) return;
        const scanner = new CameraScanner(video, decoder, {
          onStateChange: () => {
            if (!disposed) sync({ ...scanner.state, torchSupported: scanner.supportsTorch(), torchOn: scanner.isTorchOn(), canSwitch: scanner.canSwitchCamera });
          },
        });
        scannerRef.current = scanner;
        const opened = scanner.start((result) => onResultRef.current(result));
        if (held.current) scanner.hold();
        await opened;
      } catch (e) {
        if (!disposed) sync({ ...initial, status: "error", error: classifyCameraError(e) });
      }
    }
    void start(video);
    return () => {
      disposed = true;
      scannerRef.current?.stop();
      scannerRef.current = null;
    };
  }, [enabled]);

  const actions = useMemo(() => ({
    continueScanning: () => {
      held.current = false;
      scannerRef.current?.continue();
    },
    holdScanning: () => {
      held.current = true;
      scannerRef.current?.hold();
    },
    togglePause: () => {
      const scanner = scannerRef.current;
      if (scanner?.isPaused) return scanner.resume();
      scanner?.pause();
    },
    toggleTorch: () => scannerRef.current?.setTorch(!scannerRef.current.isTorchOn()).catch(() => {}),
    switchCamera: () => scannerRef.current?.switchCamera().catch(() => {}),
  }), []);
  return { videoRef, state: enabled ? state : initial, actions };
}
