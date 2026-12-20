/** A browser, a code layer and a verified branch, drawn in parallel projection. */
export function Blueprint() {
  return (
    <svg viewBox="0 0 600 480" aria-hidden="true" className="blueprint" fill="none">
      <defs>
        <linearGradient id="pane" x2="1" y2="1">
          <stop stopColor="#91beff" stopOpacity=".72" />
          <stop offset=".5" stopColor="#305bc6" stopOpacity=".86" />
          <stop offset="1" stopColor="#0e2565" />
        </linearGradient>
        <linearGradient id="edge" x2="1">
          <stop stopColor="#3758bd" />
          <stop offset=".5" stopColor="#86bcff" />
          <stop offset="1" stopColor="#1b3893" />
        </linearGradient>
        <pattern id="grid" width="60" height="32" patternUnits="userSpaceOnUse">
          <path d="M0 0L60 32M60 0L0 32" stroke="#a9c9ff" opacity=".18" />
        </pattern>
        <g id="sheet">
          <path
            d="M-176 0v11q0 6 11 12l152 81q13 7 26 0l152-81q11-6 11-12V0"
            fill="url(#edge)"
            stroke="#84a4ee"
          />
          <path
            d="M-165 -11L-13 -92Q0 -99 13 -92L165 -11Q187 0 165 11L13 92Q0 99-13 92L-165 11Q-187 0-165-11Z"
            fill="url(#pane)"
            stroke="#c7e0ff"
            strokeWidth="1.6"
          />
        </g>
      </defs>
      <rect width="600" height="480" fill="url(#grid)" />
      <g stroke="#82adff" strokeWidth="1.7">
        <path d="M0 158l120 64 90-48M600 320l-120-64-180 96-240-128-60 32M600 160l-120 64-120-64" />
        <path d="M300 0v445M120 96v250M480 96v250" strokeDasharray="5 8" />
        {[
          [60, 190],
          [120, 222],
          [480, 224],
          [540, 288],
          [300, 445],
        ].map(([x, y]) => (
          <circle key={x} cx={x} cy={y} r="4" fill="#dcf5ff" />
        ))}
      </g>
      <use href="#sheet" x="300" y="317" />
      <use href="#sheet" x="300" y="237" />
      <use href="#sheet" x="300" y="157" />
      <g transform="matrix(.94 .5 -.94 .5 300 73)" stroke="white" strokeWidth="3">
        <rect width="168" height="168" rx="14" fill="#1a3e96" />
        <path d="M0 34H168" opacity=".65" />
        {[16, 29, 42].map((x) => (
          <circle key={x} cx={x} cy="18" r="3.3" fill="#c2e6ff" stroke="none" />
        ))}
        <path
          d="M59 74L33 101L59 128M109 74L135 101L109 128M94 65L74 136"
          strokeWidth="8"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </g>
      <g transform="translate(424 279)">
        <circle r="45" fill="#172c69" stroke="#659af9" strokeWidth="2" />
        <circle r="36" fill="#6de5cc" />
        <path
          d="M-15 0l10 11 21-23"
          stroke="#103854"
          strokeWidth="6"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </g>
    </svg>
  );
}
