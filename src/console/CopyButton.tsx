/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { useCallback, useState } from 'react';
import { Button } from '@primer/react';
import { CheckIcon, CopyIcon } from '@primer/octicons-react';

/** Copies a text, and says so for two seconds (as agent-ready's report does). */
export function CopyButton({
  text,
  children,
  variant = 'default',
  size = 'medium',
  label,
}: {
  text: string;
  children: string;
  variant?: 'default' | 'primary' | 'invisible';
  size?: 'small' | 'medium';
  /** What a screen reader hears, when the button's text alone does not say what is copied. */
  label?: string;
}) {
  const [copied, setCopied] = useState(false);
  const copy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // A browser that refuses the clipboard: select-and-copy still works.
      const area = document.createElement('textarea');
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand('copy');
      area.remove();
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }, [text]);
  return (
    <Button
      variant={variant}
      size={size}
      leadingVisual={copied ? CheckIcon : CopyIcon}
      onClick={copy}
      aria-label={label}
    >
      {copied ? 'Copied' : children}
    </Button>
  );
}
