import React, { useEffect, useState } from "react";

const Widget = () => {
  const [n, setN] = useState(0);

  useEffect(() => {
    const t = setTimeout(() => setN(1), 500);
  });

  return (
    <div data-testid="widget">
      <span>Static label</span>
    </div>
  );
};

export default Widget;
