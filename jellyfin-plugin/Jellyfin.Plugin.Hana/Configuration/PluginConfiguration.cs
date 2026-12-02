using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.Hana.Configuration;

/// <summary>
/// Plugin configuration: how to reach Hana and how to present its metadata.
/// </summary>
public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>
    /// Gets or sets the base URL of the Hana API (no trailing slash). When Hana
    /// shares GluetunVPN's network, this is the Unraid IP + the port published
    /// on the GluetunVPN container.
    /// </summary>
    public string ScraperBaseUrl { get; set; } = "http://192.168.1.10:8090";

    /// <summary>
    /// Gets or sets the HTTP timeout in seconds. A first-time scrape hits four
    /// providers and translates through LocalAI, so allow a couple of minutes.
    /// </summary>
    public int TimeoutSeconds { get; set; } = 180;

    /// <summary>Gets or sets a value indicating whether unknown ids are scraped on demand.</summary>
    public bool ScrapeOnDemand { get; set; } = true;

    /// <summary>
    /// Gets or sets the title format. Tokens: {id}, {title}, {title_orig}.
    /// </summary>
    public string TitleFormat { get; set; } = "{title}";

    /// <summary>Gets or sets a value indicating whether romanized names are used for people.</summary>
    public bool PreferEnglishNames { get; set; } = true;

    /// <summary>Gets or sets a value indicating whether label/series/variant tags are added.</summary>
    public bool AddTags { get; set; } = true;

    /// <summary>Gets or sets the parental rating applied to every item (empty = leave as is).</summary>
    public string OfficialRating { get; set; } = "XXX";
}
