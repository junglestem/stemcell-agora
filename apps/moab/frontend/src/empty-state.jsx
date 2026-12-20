import React, { useLayoutEffect, useRef } from "react";

// Analytics clones the server-rendered E18 include so both renderers share its markup.
export function EmptyState({ icon, heading, body }) {
  const host = useRef(null);
  useLayoutEffect(() => {
    const template = document.getElementById(`analytics-empty-${icon}`);
    const state = template.content.cloneNode(true);
    state.querySelector(".empty-state-heading").textContent = heading;
    const description = state.querySelector(".empty-state-body");
    if (body) description.textContent = body;
    else description.remove();
    host.current.replaceChildren(state);
  }, [icon, heading, body]);
  return <div ref={host} />;
}

export const noData = <EmptyState icon="chart" heading="No data yet" body="Data will appear here when it becomes available." />;
export const noRows = <EmptyState icon="search" heading="No matching rows" body="No records match the current selection." />;
