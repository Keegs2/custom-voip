/**
 * Avatar — a rounded, gradient-filled initial tile coloured deterministically
 * from the user's name.
 */

import { getAvatarColor } from '../helpers';

interface AvatarProps {
  name: string;
  size?: number;
}

export function Avatar({ name, size = 64 }: AvatarProps) {
  const color = getAvatarColor(name);
  return (
    <div
      style={{
        width: size,
        height: size,
        borderRadius: size * 0.25,
        background: `linear-gradient(135deg, color-mix(in srgb, ${color} 19%, transparent) 0%, color-mix(in srgb, ${color} 9%, transparent) 100%)`,
        border: `2px solid color-mix(in srgb, ${color} 31%, transparent)`,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontSize: size * 0.4,
        fontWeight: 800,
        color,
        flexShrink: 0,
        letterSpacing: '-0.02em',
        boxShadow: `0 0 24px color-mix(in srgb, ${color} 13%, transparent)`,
      }}
    >
      {name.charAt(0).toUpperCase()}
    </div>
  );
}
