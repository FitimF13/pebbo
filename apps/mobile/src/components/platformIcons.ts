import approval from '../../assets/icons/approval.png';
import bell from '../../assets/icons/bell.png';
import chat from '../../assets/icons/chat.png';
import memory from '../../assets/icons/memory.png';
import send from '../../assets/icons/send.png';
import settings from '../../assets/icons/settings.png';
import trash from '../../assets/icons/trash.png';
import type { IconName } from './Icons';
import type { PlatformIcon } from './nativeButton.types';

/** Icons inside native controls. They are part of the phone or the app, nothing is downloaded. */
export const PLATFORM_ICONS = {
  chat: { ios: 'bubble.left', android: chat },
  bell: { ios: 'bell', android: bell },
  approval: { ios: 'checkmark.shield', android: approval },
  memory: { ios: 'bookmark', android: memory },
  settings: { ios: 'gearshape', android: settings },
  send: { ios: 'arrow.up', android: send },
  trash: { ios: 'trash', android: trash },
} satisfies Partial<Record<IconName, PlatformIcon>>;
