package provider

import (
	"context"
	"os"

	"github.com/hashicorp/terraform-plugin-framework/datasource"
	"github.com/hashicorp/terraform-plugin-framework/provider"
	"github.com/hashicorp/terraform-plugin-framework/provider/schema"
	"github.com/hashicorp/terraform-plugin-framework/resource"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/nbedarkar/terraform-provider-lambda/internal/client"
)

func New() provider.Provider {
	return &lambdaProvider{}
}

type lambdaProvider struct{}

type providerModel struct {
	APIKey   types.String `tfsdk:"api_key"`
	Endpoint types.String `tfsdk:"endpoint"`
}

func (p *lambdaProvider) Metadata(_ context.Context, _ provider.MetadataRequest, resp *provider.MetadataResponse) {
	resp.TypeName = "lambda"
}

func (p *lambdaProvider) Schema(_ context.Context, _ provider.SchemaRequest, resp *provider.SchemaResponse) {
	resp.Schema = schema.Schema{
		MarkdownDescription: "Terraform provider for one Lambda Cloud on-demand instance. " +
			"The API key is read from LAMBDA_API_KEY. Creating a lambda_instance launches a billed GPU instance.",
		Attributes: map[string]schema.Attribute{
			"api_key": schema.StringAttribute{
				Optional:  true,
				Sensitive: true,
				MarkdownDescription: "Lambda Cloud API key. Prefer leaving this unset and exporting LAMBDA_API_KEY. " +
					"A value set here is stored in Terraform state.",
			},
			"endpoint": schema.StringAttribute{
				Optional:            true,
				MarkdownDescription: "API base URL. Defaults to https://cloud.lambda.com/api/v1.",
			},
		},
	}
}

func (p *lambdaProvider) Configure(ctx context.Context, req provider.ConfigureRequest, resp *provider.ConfigureResponse) {
	var config providerModel
	resp.Diagnostics.Append(req.Config.Get(ctx, &config)...)
	if resp.Diagnostics.HasError() {
		return
	}
	apiKey := os.Getenv("LAMBDA_API_KEY")
	if !config.APIKey.IsNull() && !config.APIKey.IsUnknown() && config.APIKey.ValueString() != "" {
		apiKey = config.APIKey.ValueString()
	}
	if apiKey == "" {
		resp.Diagnostics.AddError(
			"Missing Lambda API key",
			"Export LAMBDA_API_KEY. The provider does not read the key from a committed tfvars file.",
		)
		return
	}
	endpoint := client.DefaultBaseURL
	if !config.Endpoint.IsNull() && !config.Endpoint.IsUnknown() && config.Endpoint.ValueString() != "" {
		endpoint = config.Endpoint.ValueString()
	}
	api, err := client.New(endpoint, apiKey)
	if err != nil {
		resp.Diagnostics.AddError("Lambda client", err.Error())
		return
	}
	resp.ResourceData = api
}

func (p *lambdaProvider) Resources(_ context.Context) []func() resource.Resource {
	return []func() resource.Resource{newInstanceResource}
}

func (p *lambdaProvider) DataSources(_ context.Context) []func() datasource.DataSource {
	return nil
}
