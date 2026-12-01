using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.Hana.Configuration;

/// <summary>
/// Plugin configuration: how to reach the scraper service.
/// </summary>
public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>
    /// Base URL of the Hana API (no trailing slash).
    /// </summary>
    public string ScraperBaseUrl { get; set; } = "http://192.168.1.1:8090";

    /// <summary>
    /// HTTP timeout in seconds for scraper calls.
    /// </summary>
    public int TimeoutSeconds { get; set; } = 30;

    /// <summary>
    /// When the scraper has no record yet, ask it to scrape the id on demand.
    /// Slow (multi-provider) but makes the plugin self-sufficient.
    /// </summary>
    public bool ScrapeOnDemand { get; set; } = true;
}
