import { useI18n } from "./i18n";
import { useEffect, useRef, useState } from "react";

export function VioImages() {
  const { tr } = useI18n();
  const panel = useRef<HTMLDivElement>(null);
  const [live, setLive] = useState([false, false]);

  useEffect(() => {
    const images = Array.from(panel.current!.querySelectorAll("img"));
    const expiry: (number | undefined)[] = [];
    let socket: WebSocket;
    let retry: number | undefined;

    function clear(image: HTMLImageElement, camera: number) {
      window.clearTimeout(expiry[camera]);
      expiry[camera] = undefined;
      URL.revokeObjectURL(image.src);
      image.removeAttribute("src");
      setLive((previous) => previous.map((value, i) => i === camera ? false : value));
    }

    images.forEach((image, camera) => {
      image.onload = () => {
        if (!expiry[camera]) {
          setLive((previous) => previous.map((value, i) => i === camera ? true : value));
        }
        window.clearTimeout(expiry[camera]);
        expiry[camera] = window.setTimeout(() => clear(image, camera), 2000);
      };
      image.onerror = () => clear(image, camera);
    });

    function connect() {
      socket = new WebSocket(
        `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/vio/images`
      );
      socket.binaryType = "arraybuffer";
      socket.onmessage = ({ data }) => {
        // Empty packets are heartbeats. Skip frames while the previous JPEG decodes.
        if (!data.byteLength) return;
        const packet = new Uint8Array(data);
        const image = images[packet[0]];
        if (!image || !image.complete) return;
        URL.revokeObjectURL(image.src);
        image.src = URL.createObjectURL(new Blob([packet.subarray(1)], { type: "image/jpeg" }));
      };
      socket.onclose = () => {
        images.forEach(clear);
        retry = window.setTimeout(connect, 1500);
      };
    }

    connect();
    return () => {
      window.clearTimeout(retry);
      socket.onmessage = socket.onclose = null;
      socket.close();
      images.forEach((image, camera) => {
        image.onload = image.onerror = null;
        window.clearTimeout(expiry[camera]);
        URL.revokeObjectURL(image.src);
      });
    };
  }, []);

  return <div className="vio-images" ref={panel} hidden={!live.some(Boolean)}>
    {[tr("左目"), tr("右目")].map((name, camera) => <div className="camera-view" key={camera}>
      <div className="camera-label">CAM {camera}<span className="camera-name">{name}</span></div>
      <img alt={tr("VIO {0}实时画面", name)} hidden={!live[camera]} />
      {!live[camera] && <div className="camera-empty"><p>{tr("等待")}{name}{tr("画面")}</p></div>}
    </div>)}
  </div>;
}
