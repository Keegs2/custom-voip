import { useId, type ReactNode } from 'react';
import { Mic, Volume2 } from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';

interface SelectProps {
  label: string;
  icon: ReactNode;
  value: string | null;
  onChange: (deviceId: string) => void;
  devices: MediaDeviceInfo[];
}

function DeviceSelect({ label, icon, value, onChange, devices }: SelectProps) {
  const id = useId();
  if (devices.length === 0) return null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
      <label htmlFor={id} className="sp-label">
        {icon}
        {label}
      </label>
      <select
        id={id}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value)}
        className="sp-select sp-hl"
      >
        {devices.map((device) => (
          <option key={device.deviceId} value={device.deviceId}>
            {device.label || `Device ${device.deviceId.slice(0, 8)}`}
          </option>
        ))}
      </select>
    </div>
  );
}

export function DeviceSelector() {
  const {
    audioInputDevices,
    audioOutputDevices,
    selectedMicId,
    selectedSpeakerId,
    selectMic,
    selectSpeaker,
  } = useSoftphone();

  const hasDevices = audioInputDevices.length > 0 || audioOutputDevices.length > 0;

  if (!hasDevices) {
    return (
      <div className="sp-note">
        No audio devices found. Allow microphone access in the browser to list them.
      </div>
    );
  }

  return (
    <>
      <DeviceSelect
        label="Microphone"
        icon={<Mic size={14} aria-hidden="true" />}
        value={selectedMicId}
        onChange={selectMic}
        devices={audioInputDevices}
      />
      <DeviceSelect
        label="Speaker"
        icon={<Volume2 size={14} aria-hidden="true" />}
        value={selectedSpeakerId}
        onChange={selectSpeaker}
        devices={audioOutputDevices}
      />
    </>
  );
}
