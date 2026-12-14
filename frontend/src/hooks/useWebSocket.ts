import { useRef, useCallback, useEffect } from 'react';
interface UseWebSocketOptions { onMessage?: (data: any) => void; autoReconnect?: boolean; maxRetries?: number; baseDelay?: number; }
export function useWebSocket(options: UseWebSocketOptions = {}) {
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const socket = useRef<WebSocket | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const generation = useRef(0);
  const disconnect = useCallback(() => {
    generation.current++;
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    const previous = socket.current;
    socket.current = null;
    previous?.close(1000);
  }, []);
  const connect = useCallback((url: string) => {
    disconnect();
    const ticket = generation.current;
    let retries = 0;
    const open = () => {
      if (ticket !== generation.current) return;
      const ws = new WebSocket(url);
      socket.current = ws;
      ws.onopen = () => {
        if (ticket === generation.current) ws.send(JSON.stringify({ token: localStorage.getItem('token') || '' }));
      };
      ws.onmessage = event => {
        if (ticket !== generation.current) return;
        let data;
        try { data = JSON.parse(event.data); } catch { return; }
        optionsRef.current.onMessage?.(data);
      };
      ws.onclose = event => {
        if (ticket !== generation.current || event.code === 1000 || event.code === 4401 || event.code === 4404) return;
        const config = optionsRef.current;
        if (config.autoReconnect !== false && retries < (config.maxRetries ?? 5)) {
          timer.current = setTimeout(open, (config.baseDelay ?? 1000) * 2 ** retries++);
        }
      };
    };
    open();
  }, [disconnect]);
  useEffect(() => disconnect, [disconnect]);
  const send = useCallback((data: any) => {
    if (socket.current?.readyState === WebSocket.OPEN) socket.current.send(typeof data === 'string' ? data : JSON.stringify(data));
  }, []);
  return { connect, disconnect, send };
}
