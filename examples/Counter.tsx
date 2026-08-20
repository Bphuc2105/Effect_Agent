import { useEffect, useState } from "react";

export default function Counter({ initial = 0, step = 1 }) {
  const [count, setCount] = useState(initial);

  useEffect(() => {
    const id = setInterval(() => setCount(count + step), 1000);
    const handler = () => setCount(0);
    window.addEventListener("resize", handler);
  });

  useEffect(async () => {
    const r = await fetch("/api");
    setData(await r.json());
  }, [count]);

  fetch("/render-time");

  return (
    <div className="box">
      <h1 title="welcome">{count}</h1>
      {items.map((it) => <li>{it.name}</li>)}
    </div>
  );
}
