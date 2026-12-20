/** Original team sprites on a 48 by 48 grid. */
export default function Robot({ team }: { team: "red" | "blue" }) {
  const blue = team === "blue";
  const color = blue ? "#408cff" : "#ff4a46";
  const shade = blue ? "#2450c6" : "#c62639";
  const light = blue ? "#92cdff" : "#ff9b7f";
  const glow = blue ? "#78f6ff" : "#ffdf69";
  const ink = "#171821";
  return (
    <svg className="sprite" viewBox="0 0 48 48" aria-hidden="true"
      fill={ink} shapeRendering="crispEdges">
      <path opacity=".15" d="M7 44h29v1h5v2h-5v1H7v-1H3v-2h4z" />
      <g transform={blue ? "translate(48 0) scale(-1 1)" : undefined}>
        {/* Feet, joints and torso */}
        <path d="M11 26h20v4h3v6h-2v3h3v2h2v5H24v-6h-5v4h-2v2H5v-6h2v-2h4v-3H8v-6h3z" />
        <path fill="#4a4860" d="M13 35h5v3h-5zm12 0h5v3h-5z" />
        <path fill={shade} d="M9 40h7v4H7v-2h2zm17 0h5v1h2v1h2v2h-9z" />
        <path fill={color} d="M9 40h6v2H9zm17 0h5v1h2v1h-7zm-12-12h15v6h-2v2H16v-2h-2z" />
        <path fill={shade} d="M14 28h15v2H14zm1 4h2v2h8v2h-9v-2h-1z" />
        <path d="M20 31h6v3h-6z" />
        <path fill={glow} d="M21 31h4v2h-4z" />
        {/* Helmet and headset */}
        {blue ? (
          <>
            <path d="M14 10V6h-2V2h2V0h5v2h1v4h-2v4z" />
            <path fill={glow} d="M14 2h4v3h-4z" />
          </>
        ) : (
          <>
            <path d="M7 15V3h3v2h2v2h3v2h2v6zm19-4V8h3V6h2V4h3v11h-8z" />
            <path fill="#ffca39" d="M9 8h2v1h2v4H9zm20 1h2V8h1v5h-3z" />
          </>
        )}
        <path d="M7 13h3v-3h4V8h15v2h4v2h3v4h2v9h-3v3h-4v2H12v-2H8v-3H4v-9h3z" />
        <path fill={color} d="M9 14h3v-2h3v-2h13v2h4v2h2v3h2v7h-3v2h-3v2H13v-2H9z" />
        <path fill={light} d="M12 12h3v-2h12v2H16v2h-4v3H9v-3h3z" />
        <path fill={shade} d="M9 19h4v5h2v2h16v2H13v-2H9z" />
        {blue && <path fill="white" d="M22 10h4v2h2v4h-4v-4h-2z" />}
        <path d="M6 16h5v2h2v8H6z" />
        <path fill={shade} d="M6 18h5v6H6z" />
        <path fill={light} d="M6 18h3v4H6z" />
        <path d="M15 17h2v-2h17v2h2v7h-2v2H17v-2h-2z" />
        <path fill="#353448" d="M17 17h15v1H19v4h-2z" />
        {blue ? (
          <path fill={glow} d="M21 18h3v5h-3zm9 0h3v5h-3z" />
        ) : (
          <path fill={glow} d="M19 18h3v1h2v1h2v3h-4v-1h-2v-2h-1zm14 0h2v3h-1v1h-2v1h-3v-3h2v-1h2z" />
        )}
        {/* Back fist */}
        <path d="M5 27h7v2h2v7h-3v2H4v-2H2v-6h3z" />
        <path fill={color} d="M6 29h5v2h1v3H9v2H5v-2H4v-3h2z" />
        <path fill={light} d="M6 29h4v2H6zm-2 2h2v2H4z" />
        <path fill={shade} d="M7 34h3v2H7zm3-3h2v3h-2z" />
        {blue ? (
          <>
            <path d="M28 26h4v-1h4v-2h4v2h4v1h3v10h-2v3h-3v2h-3v2h-3v-2h-3v-2h-3v-3h-2z" />
            <path fill="#edf8ff" d="M30 28h4v-1h3v-1h2v1h3v1h3v7h-2v3h-3v1h-4v-1h-3v-3h-3z" />
            <path fill={color} d="M32 30h3v-1h5v1h3v4h-2v2h-2v2h-2v-2h-3v-2h-2z" />
            <path fill={shade} d="M38 29h2v1h3v4h-2v2h-2v2h-1z" />
          </>
        ) : (
          <>
            <path d="M30 29h4v-3h3v-2h7v2h2v8h-2v2h-9v-1h-5z" />
            <path fill={color} d="M32 31h4v-3h3v-2h4v2h1v5h-2v1h-6v-1h-4z" />
            <path fill={light} d="M39 26h4v2h-4zm-3 2h3v2h-3z" />
            <path fill={shade} d="M36 31h8v2h-2v1h-6z" />
            <path d="M40 29h1v2h-1zm3 0h1v2h-1z" />
          </>
        )}
      </g>
    </svg>
  );
}
