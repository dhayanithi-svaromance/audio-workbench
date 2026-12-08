import { useCallback, useEffect, useRef, useState } from "react";
import type { Selection } from "./timeline";

export type PlayerStatus = "loading" | "ready" | "error";

export interface Player {
  status: PlayerStatus;
  playing: boolean;
  currentTime: number;
  toggle: () => void;
  seek: (time: number) => void;
}

/**
 * Playback through an HTMLAudioElement. When a selection exists, playback is
 * confined to it: it stops at the selection end, or loops if `loop` is set.
 */
export function usePlayer(url: string, selection: Selection | null, loop: boolean): Player {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [status, setStatus] = useState<PlayerStatus>("loading");
  const [playing, setPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);

  // Latest selection/loop for the animation-frame loop without restarting it.
  const selectionRef = useRef(selection);
  const loopRef = useRef(loop);
  selectionRef.current = selection;
  loopRef.current = loop;

  useEffect(() => {
    const audio = new Audio();
    audio.preload = "auto";
    audioRef.current = audio;
    setStatus("loading");
    setPlaying(false);
    setCurrentTime(0);

    const onReady = () => setStatus("ready");
    const onError = () => setStatus("error");
    const onPlay = () => setPlaying(true);
    const onPause = () => setPlaying(false);
    audio.addEventListener("canplay", onReady);
    audio.addEventListener("error", onError);
    audio.addEventListener("play", onPlay);
    audio.addEventListener("pause", onPause);
    audio.addEventListener("ended", onPause);
    audio.src = url;

    return () => {
      audio.pause();
      audio.removeEventListener("canplay", onReady);
      audio.removeEventListener("error", onError);
      audio.removeEventListener("play", onPlay);
      audio.removeEventListener("pause", onPause);
      audio.removeEventListener("ended", onPause);
      audio.removeAttribute("src");
      audio.load();
      audioRef.current = null;
    };
  }, [url]);

  useEffect(() => {
    if (!playing) return;
    let frame = 0;
    const tick = () => {
      const audio = audioRef.current;
      if (!audio) return;
      const sel = selectionRef.current;
      if (sel && audio.currentTime >= sel.end) {
        if (loopRef.current) {
          audio.currentTime = sel.start;
        } else {
          audio.pause();
          audio.currentTime = sel.end;
        }
      }
      setCurrentTime(audio.currentTime);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing]);

  const seek = useCallback((time: number) => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.currentTime = time;
    setCurrentTime(time);
  }, []);

  const toggle = useCallback(() => {
    const audio = audioRef.current;
    if (!audio) return;
    if (!audio.paused) {
      audio.pause();
      return;
    }
    const sel = selectionRef.current;
    if (sel && (audio.currentTime < sel.start || audio.currentTime >= sel.end - 0.01)) {
      audio.currentTime = sel.start;
    }
    audio.play().catch(() => setStatus("error"));
  }, []);

  return { status, playing, currentTime, toggle, seek };
}
