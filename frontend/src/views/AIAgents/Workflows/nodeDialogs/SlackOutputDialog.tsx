import React, { useState, useEffect } from "react";
import { SlackOutputNodeData } from "../types/nodes";
import { Button } from "@/components/button";
import { RichInput } from "@/components/richInput";
import { Label } from "@/components/label";
import { Save } from "lucide-react";
import { NodeConfigPanel } from "../components/NodeConfigPanel";
import { BaseNodeDialogProps } from "./base";
import { DraggableInput } from "../components/custom/DraggableInput";
import { DraggableTextArea } from "../components/custom/DraggableTextArea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { getAllAppSettings } from "@/services/appSettings";
import { AppSetting } from "@/interfaces/app-setting.interface";
import { AppSettingDialog } from "@/views/AppSettings/components/AppSettingDialog";
import { CreateNewSelectItem } from "@/components/CreateNewSelectItem";
import { useNodeDialogState } from "./useNodeDialogState";

type SlackOutputDialogProps = BaseNodeDialogProps<
  SlackOutputNodeData,
  SlackOutputNodeData
>;

export const SlackOutputDialog: React.FC<SlackOutputDialogProps> = (props) => {
  const { isOpen, onClose, data } = props;

  const { values, setField, merged, handleSave } = useNodeDialogState(
    props,
    () => ({
      name: data.name,
      channel: data.channel || "",
      message: data.message || "",
      app_settings_id: data.app_settings_id || "",
    }),
    (v) => ({
      name: v.name,
      channel: v.channel,
      message: v.message,
      app_settings_id: v.app_settings_id || undefined,
    })
  );

  const [appSettings, setAppSettings] = useState<AppSetting[]>([]);
  const [isLoadingAppSettings, setIsLoadingAppSettings] = useState(false);
  const [isCreateSettingOpen, setIsCreateSettingOpen] = useState(false);

  useEffect(() => {
    if (isOpen) {
      // Fetch app settings
      const fetchAppSettings = async () => {
        setIsLoadingAppSettings(true);
        try {
          const settings = await getAllAppSettings();
          setAppSettings(settings);
        } catch (error) {
          // ignore
        } finally {
          setIsLoadingAppSettings(false);
        }
      };

      fetchAppSettings();
    }
  }, [isOpen, data]);

  return (
    <>
      <NodeConfigPanel
        footer={
          <>
            <Button variant="outline" onClick={onClose}>
              Cancel
            </Button>
            <Button onClick={handleSave}>
              <Save className="h-4 w-4 mr-2" />
              Save Changes
            </Button>
          </>
        }
        {...props}
        data={merged}
      >
        <div className="space-y-2">
          <Label htmlFor="name">Name</Label>
          <RichInput
            id="name"
            value={values.name}
            onChange={(e) => setField("name", e.target.value)}
            placeholder="e.g., Slack Message"
            className="w-full"
          />
        </div>
        <div className="space-y-2" data-field="app_settings_id">
          <Label htmlFor="app-settings-id">Configuration Vars (Optional)</Label>
          <Select
            value={values.app_settings_id || ""}
            onValueChange={(value) => {
              if (value === "__create__") {
                setIsCreateSettingOpen(true);
                return;
              }
              setField("app_settings_id", value || "");
            }}
            disabled={isLoadingAppSettings}
          >
            <SelectTrigger className="w-full">
              <SelectValue placeholder="Select configuration (optional)" />
            </SelectTrigger>
            <SelectContent>
              {appSettings
                .filter((setting) => {
                  const settingTypeLower = setting.type.toLowerCase();
                  return (
                    settingTypeLower === "slack" && setting.is_active === 1
                  );
                })
                .map((setting) => (
                  <SelectItem key={setting.id} value={setting.id}>
                    {setting.name}
                  </SelectItem>
                ))}
              <CreateNewSelectItem />
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-2" data-field="channel">
          <Label htmlFor="channel">Channel ID</Label>
          <DraggableInput
            id="channel"
            value={values.channel}
            onChange={(e) => setField("channel", e.target.value)}
            placeholder="e.g., C12345678 or user@example.com"
            className="w-full break-all"
          />
        </div>
        <div className="space-y-2" data-field="message">
          <Label htmlFor="message">Message</Label>
          <DraggableTextArea
            id="message"
            size="body"
            value={values.message}
            onChange={(e) => setField("message", e.target.value)}
            placeholder="e.g., Hello, how are you?"
            className="w-full"
          />
        </div>
      </NodeConfigPanel>
      <AppSettingDialog
        isOpen={isCreateSettingOpen}
        onOpenChange={setIsCreateSettingOpen}
        mode="create"
        initialType="Slack"
        disableTypeSelect
        onSettingSaved={async (created) => {
          try {
            const settings = await getAllAppSettings();
            setAppSettings(settings);
          } catch (e) {
            // ignore
          }
          if (created?.id) setField("app_settings_id", created.id);
        }}
      />
    </>
  );
};
