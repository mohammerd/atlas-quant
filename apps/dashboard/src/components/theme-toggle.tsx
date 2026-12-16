"use client";

import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { Check, Monitor, Moon, Sun } from "lucide-react";
import { useTheme } from "next-themes";
import { useSyncExternalStore } from "react";

type ThemeChoice = "light" | "dark" | "system";

const subscribe = () => () => {};
const getClientSnapshot = () => true;
const getServerSnapshot = () => false;

const themeOptions: Array<{
  value: ThemeChoice;
  label: string;
  description: string;
  icon: typeof Sun;
}> = [
  { value: "system", label: "System", description: "Follow your device setting", icon: Monitor },
  { value: "light", label: "Light", description: "Bright research canvas", icon: Sun },
  { value: "dark", label: "Dark", description: "Low-light research canvas", icon: Moon }
];

export function ThemeToggle() {
  const { setTheme, theme } = useTheme();
  const mounted = useSyncExternalStore(subscribe, getClientSnapshot, getServerSnapshot);

  const currentTheme = mounted ? (theme ?? "system") : "system";
  const CurrentIcon = currentTheme === "dark" ? Moon : currentTheme === "light" ? Sun : Monitor;

  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button
          type="button"
          className="theme-toggle"
          aria-label="Change appearance"
          title="Change appearance"
        >
          <CurrentIcon size={17} strokeWidth={1.8} aria-hidden="true" />
          <span className="sr-only">Change appearance</span>
        </button>
      </DropdownMenu.Trigger>

      <DropdownMenu.Portal>
        <DropdownMenu.Content
          className="theme-menu-content"
          align="end"
          side="bottom"
          sideOffset={9}
          collisionPadding={12}
        >
          <DropdownMenu.Label className="theme-menu-label">Appearance</DropdownMenu.Label>
          <DropdownMenu.RadioGroup
            value={currentTheme}
            onValueChange={(value) => setTheme(value as ThemeChoice)}
          >
            {themeOptions.map((option) => {
              const Icon = option.icon;
              return (
                <DropdownMenu.RadioItem
                  key={option.value}
                  className="theme-menu-item"
                  value={option.value}
                >
                  <Icon size={16} strokeWidth={1.8} aria-hidden="true" />
                  <span className="theme-menu-copy">
                    <span className="theme-menu-title">{option.label}</span>
                    <span className="theme-menu-description">{option.description}</span>
                  </span>
                  <DropdownMenu.ItemIndicator className="theme-menu-indicator">
                    <Check size={15} strokeWidth={2} aria-hidden="true" />
                  </DropdownMenu.ItemIndicator>
                </DropdownMenu.RadioItem>
              );
            })}
          </DropdownMenu.RadioGroup>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
