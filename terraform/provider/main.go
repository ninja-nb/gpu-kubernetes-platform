package main

import (
	"context"
	"flag"
	"log"

	"github.com/hashicorp/terraform-plugin-framework/providerserver"
	"github.com/nbedarkar/terraform-provider-lambda/internal/provider"
)

func main() {
	var debug bool
	flag.BoolVar(&debug, "debug", false, "run the provider under a debugger")
	flag.Parse()

	err := providerserver.Serve(context.Background(), provider.New, providerserver.ServeOpts{
		Address: "registry.local/nbedarkar/lambda",
		Debug:   debug,
	})
	if err != nil {
		log.Fatal(err)
	}
}
