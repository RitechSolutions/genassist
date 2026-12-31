import { useState } from "react";
import { Label } from "@/components/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { CreateNewSelectItem } from "@/components/CreateNewSelectItem";
import { AppSetting } from "@/interfaces/app-setting.interface";
import { AppSettingDialog } from "@/views/AppSettings/components/AppSettingDialog";

const CREATE_NEW_VALUE = "__create__";

interface GoogleConfigurationSelectProps {
  settings: AppSetting[];
  selectedId: string;
  disabled: boolean;
  onSelect: (appSettingsId: string) => void;
  onSettingCreated: () => Promise<void>;
}

export function GoogleConfigurationSelect({
  settings,
  selectedId,
  disabled,
  onSelect,
  onSettingCreated,
}: GoogleConfigurationSelectProps) {
  const [isCreateOpen, setIsCreateOpen] = useState(false);

  const handleValueChange = (value: string) => {
    if (value === CREATE_NEW_VALUE) {
      setIsCreateOpen(true);
      return;
    }
    onSelect(value);
  };

  const handleSettingSaved = async (created?: AppSetting) => {
    if (!created) return;
    await onSettingCreated();
    onSelect(created.id);
  };

  return (
    <div className="space-y-1">
      <Label htmlFor="google_drive_config_vars">
        Configuration Vars <span className="text-red-500">*</span>
      </Label>
      <Select
        value={selectedId}
        onValueChange={handleValueChange}
        disabled={disabled}
      >
        <SelectTrigger id="google_drive_config_vars">
          <SelectValue placeholder="Select configuration vars" />
        </SelectTrigger>
        <SelectContent>
          {settings.map((setting) => (
            <SelectItem key={setting.id} value={setting.id}>
              {setting.name}
            </SelectItem>
          ))}
          <CreateNewSelectItem />
        </SelectContent>
      </Select>

      <AppSettingDialog
        isOpen={isCreateOpen}
        onOpenChange={setIsCreateOpen}
        mode="create"
        initialType="Gmail"
        disableTypeSelect
        onSettingSaved={handleSettingSaved}
      />
    </div>
  );
}
