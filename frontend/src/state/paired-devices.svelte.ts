import type { ScreenDevice } from "../lib/helper-api";

class PairedDevices {
  devices = $state<ScreenDevice[]>([]);
}

export const pairedDevices = new PairedDevices();
