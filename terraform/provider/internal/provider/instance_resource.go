package provider

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/hashicorp/terraform-plugin-framework/attr"
	"github.com/hashicorp/terraform-plugin-framework/diag"
	"github.com/hashicorp/terraform-plugin-framework/path"
	"github.com/hashicorp/terraform-plugin-framework/resource"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/listdefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/listplanmodifier"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/mapdefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/planmodifier"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringdefault"
	"github.com/hashicorp/terraform-plugin-framework/resource/schema/stringplanmodifier"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/nbedarkar/terraform-provider-lambda/internal/client"
)

func newInstanceResource() resource.Resource {
	return &instanceResource{}
}

type instanceResource struct {
	client *client.Client
}

type mountModel struct {
	MountPoint   types.String `tfsdk:"mount_point"`
	FileSystemID types.String `tfsdk:"file_system_id"`
}

type instanceModel struct {
	RegionName         types.String `tfsdk:"region_name"`
	InstanceTypeName   types.String `tfsdk:"instance_type_name"`
	SSHKeyName         types.String `tfsdk:"ssh_key_name"`
	Name               types.String `tfsdk:"name"`
	Hostname           types.String `tfsdk:"hostname"`
	UserData           types.String `tfsdk:"user_data"`
	ImageID            types.String `tfsdk:"image_id"`
	ImageFamily        types.String `tfsdk:"image_family"`
	FileSystemNames    types.List   `tfsdk:"file_system_names"`
	FileSystemMounts   types.List   `tfsdk:"file_system_mounts"`
	Tags               types.Map    `tfsdk:"tags"`
	FirewallRulesetIDs types.List   `tfsdk:"firewall_ruleset_ids"`
	WorkspaceID        types.String `tfsdk:"workspace_id"`
	CreateTimeout      types.String `tfsdk:"create_timeout"`
	DeleteTimeout      types.String `tfsdk:"delete_timeout"`
	ID                 types.String `tfsdk:"id"`
	PublicIP           types.String `tfsdk:"public_ip"`
	PrivateIP          types.String `tfsdk:"private_ip"`
	Status             types.String `tfsdk:"status"`
	PriceCentsPerHour  types.Int64  `tfsdk:"price_cents_per_hour"`
	GPUs               types.Int64  `tfsdk:"gpus"`
	StorageGiB         types.Int64  `tfsdk:"storage_gib"`
}

func (r *instanceResource) Metadata(_ context.Context, req resource.MetadataRequest, resp *resource.MetadataResponse) {
	resp.TypeName = req.ProviderTypeName + "_instance"
}

func (r *instanceResource) Schema(_ context.Context, _ resource.SchemaRequest, resp *resource.SchemaResponse) {
	resp.Schema = schema.Schema{
		MarkdownDescription: "Launches one Lambda Cloud on-demand instance and terminates that same instance on destroy. " +
			"Apply bills the Lambda account. Root disk size is not a launch parameter; it is `storage_gib` on the chosen instance type.",
		Attributes: map[string]schema.Attribute{
			"region_name": schema.StringAttribute{
				Required: true, MarkdownDescription: "Lambda region code. Choose one that currently has capacity.",
				PlanModifiers: []planmodifier.String{stringplanmodifier.RequiresReplace()},
			},
			"instance_type_name": schema.StringAttribute{
				Required: true, MarkdownDescription: "Lambda instance type name, for example a 1-GPU type returned by the API.",
				PlanModifiers: []planmodifier.String{stringplanmodifier.RequiresReplace()},
			},
			"ssh_key_name": schema.StringAttribute{
				Required: true, MarkdownDescription: "Name of an SSH key already stored in Lambda. The API accepts exactly one key.",
				PlanModifiers: []planmodifier.String{stringplanmodifier.RequiresReplace()},
			},
			"name": schema.StringAttribute{
				Required:            true,
				MarkdownDescription: "Instance name, 1-64 characters. Retries adopt the managed instance with this name instead of launching another.",
			},
			"hostname": schema.StringAttribute{
				Optional: true, Computed: true,
				MarkdownDescription: "Optional hostname. Must match ^[a-z0-9][0-9a-z-]{0,62}$.",
				PlanModifiers:       []planmodifier.String{stringplanmodifier.RequiresReplace(), stringplanmodifier.UseStateForUnknown()},
			},
			"user_data": schema.StringAttribute{
				Optional: true, Sensitive: true,
				MarkdownDescription: "cloud-init user data. Plain text, 1MB maximum.",
				PlanModifiers:       []planmodifier.String{stringplanmodifier.RequiresReplace()},
			},
			"image_id": schema.StringAttribute{
				Optional: true, Computed: true,
				MarkdownDescription: "Machine image id. Leave unset to use Lambda's default image. Do not set this together with image_family.",
				PlanModifiers:       []planmodifier.String{stringplanmodifier.RequiresReplace(), stringplanmodifier.UseStateForUnknown()},
			},
			"image_family": schema.StringAttribute{
				Optional: true, Computed: true,
				MarkdownDescription: "Machine image family. Leave unset to use Lambda's default image.",
				PlanModifiers:       []planmodifier.String{stringplanmodifier.RequiresReplace(), stringplanmodifier.UseStateForUnknown()},
			},
			"file_system_names": schema.ListAttribute{
				Optional: true, Computed: true, ElementType: types.StringType,
				Default:             listdefault.StaticValue(types.ListValueMust(types.StringType, []attr.Value{})),
				MarkdownDescription: "Optional Lambda filesystem names to mount at their default paths.",
				PlanModifiers:       []planmodifier.List{listplanmodifier.RequiresReplace()},
			},
			"file_system_mounts": schema.ListNestedAttribute{
				Optional:            true,
				MarkdownDescription: "Optional filesystem mounts. mount_point must start with /home, /lambda/nfs, or /data.",
				PlanModifiers:       []planmodifier.List{listplanmodifier.RequiresReplace()},
				NestedObject: schema.NestedAttributeObject{Attributes: map[string]schema.Attribute{
					"mount_point":    schema.StringAttribute{Required: true},
					"file_system_id": schema.StringAttribute{Required: true},
				}},
			},
			"tags": schema.MapAttribute{
				Optional: true, Computed: true, ElementType: types.StringType,
				Default:             mapdefault.StaticValue(types.MapValueMust(types.StringType, map[string]attr.Value{})),
				MarkdownDescription: "Extra instance tags. The provider adds managed-by and resource-name and rejects overrides of those keys.",
			},
			"firewall_ruleset_ids": schema.ListAttribute{
				Optional: true, Computed: true, ElementType: types.StringType,
				Default:             listdefault.StaticValue(types.ListValueMust(types.StringType, []attr.Value{})),
				MarkdownDescription: "Optional Lambda firewall ruleset ids in the same region as the instance.",
				PlanModifiers:       []planmodifier.List{listplanmodifier.RequiresReplace()},
			},
			"workspace_id": schema.StringAttribute{
				Optional: true, MarkdownDescription: "Optional Lambda workspace id.",
				PlanModifiers: []planmodifier.String{stringplanmodifier.RequiresReplace()},
			},
			"create_timeout": schema.StringAttribute{
				Optional: true, Computed: true, Default: stringdefault.StaticString("15m"),
				MarkdownDescription: "How long to wait for status active and a public IP.",
			},
			"delete_timeout": schema.StringAttribute{
				Optional: true, Computed: true, Default: stringdefault.StaticString("10m"),
				MarkdownDescription: "How long to wait for the instance to reach terminated.",
			},
			"id": schema.StringAttribute{
				Computed: true, MarkdownDescription: "Lambda instance id. Destroy terminates this id.",
				PlanModifiers: []planmodifier.String{stringplanmodifier.UseStateForUnknown()},
			},
			"public_ip": schema.StringAttribute{
				Computed: true, MarkdownDescription: "Public IPv4 address.",
				PlanModifiers: []planmodifier.String{stringplanmodifier.UseStateForUnknown()},
			},
			"private_ip": schema.StringAttribute{
				Computed: true, PlanModifiers: []planmodifier.String{stringplanmodifier.UseStateForUnknown()},
			},
			"status": schema.StringAttribute{
				Computed: true, PlanModifiers: []planmodifier.String{stringplanmodifier.UseStateForUnknown()},
			},
			"price_cents_per_hour": schema.Int64Attribute{
				Computed: true, MarkdownDescription: "Price reported by Lambda for this instance type, in US cents per hour.",
			},
			"gpus":        schema.Int64Attribute{Computed: true},
			"storage_gib": schema.Int64Attribute{Computed: true, MarkdownDescription: "Root disk size reported for the instance type. The launch API does not accept a disk size."},
		},
	}
}

func (r *instanceResource) Configure(_ context.Context, req resource.ConfigureRequest, resp *resource.ConfigureResponse) {
	if req.ProviderData == nil {
		return
	}
	api, ok := req.ProviderData.(*client.Client)
	if !ok {
		resp.Diagnostics.AddError("Unexpected provider data", fmt.Sprintf("expected *client.Client, got %T", req.ProviderData))
		return
	}
	r.client = api
}

func (r *instanceResource) ValidateConfig(ctx context.Context, req resource.ValidateConfigRequest, resp *resource.ValidateConfigResponse) {
	var data instanceModel
	resp.Diagnostics.Append(req.Config.Get(ctx, &data)...)
	if resp.Diagnostics.HasError() || configIncomplete(data) {
		return
	}
	launch, diags := launchFromModel(ctx, data)
	resp.Diagnostics.Append(diags...)
	if resp.Diagnostics.HasError() {
		return
	}
	if err := client.ValidateLaunch(launch); err != nil {
		resp.Diagnostics.AddError("Invalid Lambda instance configuration", err.Error())
	}
}

func (r *instanceResource) Create(ctx context.Context, req resource.CreateRequest, resp *resource.CreateResponse) {
	var plan instanceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	if resp.Diagnostics.HasError() {
		return
	}
	if r.client == nil {
		resp.Diagnostics.AddError("Lambda client is not configured", "Set LAMBDA_API_KEY before applying.")
		return
	}
	launch, diags := launchFromModel(ctx, plan)
	resp.Diagnostics.Append(diags...)
	if resp.Diagnostics.HasError() {
		return
	}
	timeout, err := time.ParseDuration(plan.CreateTimeout.ValueString())
	if err != nil {
		resp.Diagnostics.AddAttributeError(path.Root("create_timeout"), "Invalid create_timeout", err.Error())
		return
	}
	launch.WaitTimeout = timeout
	created, err := r.client.CreateInstance(ctx, launch)
	if err != nil {
		resp.Diagnostics.AddError(
			"Lambda instance launch failed",
			err.Error()+" If an instance id is included, it was terminated or could not be terminated. Do not run apply again until you confirm the account has no unexpected instance.",
		)
		return
	}
	applyInstance(&plan, created)
	resp.Diagnostics.Append(resp.State.Set(ctx, &plan)...)
}

func (r *instanceResource) Read(ctx context.Context, req resource.ReadRequest, resp *resource.ReadResponse) {
	var state instanceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}
	if r.client == nil {
		resp.Diagnostics.AddError("Lambda client is not configured", "Set LAMBDA_API_KEY before refreshing.")
		return
	}
	found, err := r.client.GetInstance(ctx, state.ID.ValueString())
	if err != nil {
		if isNotFound(err) {
			resp.State.RemoveResource(ctx)
			return
		}
		resp.Diagnostics.AddError("Failed to read Lambda instance", err.Error())
		return
	}
	if found.Status == "terminated" {
		resp.State.RemoveResource(ctx)
		return
	}
	applyInstance(&state, found)
	resp.Diagnostics.Append(resp.State.Set(ctx, &state)...)
}

func (r *instanceResource) Update(ctx context.Context, req resource.UpdateRequest, resp *resource.UpdateResponse) {
	var plan instanceModel
	resp.Diagnostics.Append(req.Plan.Get(ctx, &plan)...)
	if resp.Diagnostics.HasError() {
		return
	}
	if r.client == nil {
		resp.Diagnostics.AddError("Lambda client is not configured", "Set LAMBDA_API_KEY before applying.")
		return
	}
	tags, diags := userTags(ctx, plan.Tags)
	resp.Diagnostics.Append(diags...)
	if resp.Diagnostics.HasError() {
		return
	}
	managed, err := client.ManagedTags(plan.Name.ValueString(), tags)
	if err != nil {
		resp.Diagnostics.AddError("Invalid tags", err.Error())
		return
	}
	updated, err := r.client.UpdateInstance(ctx, plan.ID.ValueString(), plan.Name.ValueString(), managed)
	if err != nil {
		resp.Diagnostics.AddError("Failed to update Lambda instance", err.Error())
		return
	}
	applyInstance(&plan, updated)
	resp.Diagnostics.Append(resp.State.Set(ctx, &plan)...)
}

func (r *instanceResource) Delete(ctx context.Context, req resource.DeleteRequest, resp *resource.DeleteResponse) {
	var state instanceModel
	resp.Diagnostics.Append(req.State.Get(ctx, &state)...)
	if resp.Diagnostics.HasError() {
		return
	}
	if r.client == nil {
		resp.Diagnostics.AddError("Lambda client is not configured", "Set LAMBDA_API_KEY before destroying.")
		return
	}
	timeout, err := time.ParseDuration(state.DeleteTimeout.ValueString())
	if err != nil {
		resp.Diagnostics.AddAttributeError(path.Root("delete_timeout"), "Invalid delete_timeout", err.Error())
		return
	}
	if err := r.client.DestroyInstance(ctx, state.ID.ValueString(), timeout, 5*time.Second); err != nil {
		resp.Diagnostics.AddError(
			"Failed to terminate Lambda instance",
			fmt.Sprintf("instance %s was not confirmed terminated: %s", state.ID.ValueString(), err.Error()),
		)
		return
	}
}

func (r *instanceResource) ImportState(ctx context.Context, req resource.ImportStateRequest, resp *resource.ImportStateResponse) {
	resource.ImportStatePassthroughID(ctx, path.Root("id"), req, resp)
}

func launchFromModel(ctx context.Context, model instanceModel) (client.LaunchRequest, diag.Diagnostics) {
	var diags diag.Diagnostics
	names, nameDiags := stringsFromList(ctx, model.FileSystemNames)
	diags.Append(nameDiags...)
	rules, ruleDiags := stringsFromList(ctx, model.FirewallRulesetIDs)
	diags.Append(ruleDiags...)
	tags, tagDiags := userTags(ctx, model.Tags)
	diags.Append(tagDiags...)
	mounts, mountDiags := mountsFromList(ctx, model.FileSystemMounts)
	diags.Append(mountDiags...)
	req := client.LaunchRequest{
		RegionName:         value(model.RegionName),
		InstanceTypeName:   value(model.InstanceTypeName),
		SSHKeyName:         value(model.SSHKeyName),
		Name:               value(model.Name),
		Hostname:           value(model.Hostname),
		UserData:           value(model.UserData),
		ImageID:            value(model.ImageID),
		ImageFamily:        value(model.ImageFamily),
		FileSystemNames:    names,
		FileSystemMounts:   mounts,
		Tags:               tags,
		FirewallRulesetIDs: rules,
		WorkspaceID:        value(model.WorkspaceID),
	}
	return req, diags
}

func applyInstance(model *instanceModel, inst *client.Instance) {
	model.ID = types.StringValue(inst.ID)
	model.Status = types.StringValue(inst.Status)
	model.PublicIP = types.StringValue(inst.IP)
	model.PrivateIP = types.StringValue(inst.PrivateIP)
	model.PriceCentsPerHour = types.Int64Value(int64(inst.PriceCentsPerHour))
	model.GPUs = types.Int64Value(int64(inst.GPUs))
	model.StorageGiB = types.Int64Value(int64(inst.StorageGiB))
	if inst.RegionName != "" {
		model.RegionName = types.StringValue(inst.RegionName)
	}
	if inst.InstanceTypeName != "" {
		model.InstanceTypeName = types.StringValue(inst.InstanceTypeName)
	}
	if len(inst.SSHKeyNames) == 1 {
		model.SSHKeyName = types.StringValue(inst.SSHKeyNames[0])
	}
	if inst.Name != "" {
		model.Name = types.StringValue(inst.Name)
	}
	if inst.Hostname != "" {
		model.Hostname = types.StringValue(inst.Hostname)
	}
	if inst.ImageID != "" {
		model.ImageID = types.StringValue(inst.ImageID)
	}
	if inst.ImageFamily != "" {
		model.ImageFamily = types.StringValue(inst.ImageFamily)
	}
	model.FileSystemNames = toStringList(inst.FileSystemNames)
	model.FirewallRulesetIDs = toStringList(inst.FirewallRulesetIDs)
	model.Tags = toUserTagMap(inst.Tags)
	if len(inst.FileSystemMounts) > 0 {
		model.FileSystemMounts = toMountList(inst.FileSystemMounts)
	}
}

func value(input types.String) string {
	if input.IsNull() || input.IsUnknown() {
		return ""
	}
	return input.ValueString()
}

func stringsFromList(ctx context.Context, input types.List) ([]string, diag.Diagnostics) {
	if input.IsNull() || input.IsUnknown() {
		return nil, nil
	}
	var out []string
	diags := input.ElementsAs(ctx, &out, false)
	return out, diags
}

func userTags(ctx context.Context, input types.Map) (map[string]string, diag.Diagnostics) {
	if input.IsNull() || input.IsUnknown() {
		return map[string]string{}, nil
	}
	out := map[string]string{}
	diags := input.ElementsAs(ctx, &out, false)
	return out, diags
}

func mountsFromList(ctx context.Context, input types.List) ([]client.FilesystemMount, diag.Diagnostics) {
	if input.IsNull() || input.IsUnknown() {
		return nil, nil
	}
	var models []mountModel
	diags := input.ElementsAs(ctx, &models, false)
	mounts := make([]client.FilesystemMount, 0, len(models))
	for _, model := range models {
		mounts = append(mounts, client.FilesystemMount{
			MountPoint:   value(model.MountPoint),
			FileSystemID: value(model.FileSystemID),
		})
	}
	return mounts, diags
}

func toStringList(values []string) types.List {
	if values == nil {
		values = []string{}
	}
	elems := make([]attr.Value, len(values))
	for i, value := range values {
		elems[i] = types.StringValue(value)
	}
	return types.ListValueMust(types.StringType, elems)
}

func toUserTagMap(tags []client.Tag) types.Map {
	elems := map[string]attr.Value{}
	for _, tag := range tags {
		if tag.Key == client.ManagedByTag || tag.Key == client.ResourceNameTag {
			continue
		}
		elems[tag.Key] = types.StringValue(tag.Value)
	}
	return types.MapValueMust(types.StringType, elems)
}

func toMountList(mounts []client.FilesystemMount) types.List {
	attrTypes := map[string]attr.Type{
		"mount_point":    types.StringType,
		"file_system_id": types.StringType,
	}
	if len(mounts) == 0 {
		return types.ListNull(types.ObjectType{AttrTypes: attrTypes})
	}
	elems := make([]attr.Value, len(mounts))
	for i, mount := range mounts {
		obj, diags := types.ObjectValue(attrTypes, map[string]attr.Value{
			"mount_point":    types.StringValue(mount.MountPoint),
			"file_system_id": types.StringValue(mount.FileSystemID),
		})
		if diags.HasError() {
			return types.ListNull(types.ObjectType{AttrTypes: attrTypes})
		}
		elems[i] = obj
	}
	return types.ListValueMust(types.ObjectType{AttrTypes: attrTypes}, elems)
}

func isNotFound(err error) bool {
	return errors.Is(err, client.ErrNotFound)
}

func configIncomplete(model instanceModel) bool {
	fields := []types.String{
		model.RegionName, model.InstanceTypeName, model.SSHKeyName, model.Name,
		model.Hostname, model.UserData, model.ImageID, model.ImageFamily, model.WorkspaceID,
	}
	for _, field := range fields {
		if field.IsUnknown() {
			return true
		}
	}
	return model.Tags.IsUnknown() || model.FileSystemNames.IsUnknown() || model.FileSystemMounts.IsUnknown() || model.FirewallRulesetIDs.IsUnknown()
}
