using System.Collections.Concurrent;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Hana;

/// <summary>
/// "Refresh" for the Edit images -> Search dialog. Jellyfin's dialog cannot be
/// given extra buttons, but it lists every image provider in its Source
/// drop-down. Picking "Hana: search again" there makes Hana look the item up
/// on every source again, then shows the fresh results.
///
/// With Source = All, Jellyfin calls every provider at once; this provider
/// then stays silent (the normal "Hana" provider answers) so opening the
/// dialog or a library refresh never triggers a slow re-search.
/// </summary>
internal static class HanaSearchAgain
{
    public const string ProviderName = "Hana: search again";

    private static readonly ConcurrentDictionary<Guid, DateTime> MainCalls = new();

    /// <summary>The normal Hana image provider was asked for this item.</summary>
    public static void MarkMain(BaseItem item)
    {
        var now = DateTime.UtcNow;
        MainCalls[item.Id] = now;
        if (MainCalls.Count > 500)
        {
            foreach (var old in MainCalls.Where(kv => now - kv.Value > TimeSpan.FromMinutes(5)).ToList())
            {
                MainCalls.TryRemove(old.Key, out _);
            }
        }
    }

    /// <summary>
    /// True when this provider was picked on its own in the Source list
    /// (no normal Hana call for the same item at the same moment).
    /// </summary>
    public static async Task<bool> IsSoloAsync(BaseItem item, CancellationToken cancellationToken)
    {
        var started = DateTime.UtcNow;
        await Task.Delay(400, cancellationToken).ConfigureAwait(false);
        return !(MainCalls.TryGetValue(item.Id, out var t) && t >= started.AddMilliseconds(-500));
    }

    /// <summary>Re-searching every source can take a while (browser tiers).</summary>
    public static HttpClient CreateSlowClient(IHttpClientFactory clients, Configuration.PluginConfiguration config)
    {
        var http = clients.CreateClient();
        http.Timeout = TimeSpan.FromSeconds(Math.Max(180, config.TimeoutSeconds));
        return http;
    }
}

/// <summary>Movie posters / fanart: search every source again.</summary>
public class HanaImageSearchAgainProvider(IHttpClientFactory clients, ILogger<HanaImageProvider> logger)
    : IRemoteImageProvider, IHasOrder
{
    /// <inheritdoc />
    public string Name => HanaSearchAgain.ProviderName;

    /// <inheritdoc />
    public int Order => 1;

    /// <inheritdoc />
    public bool Supports(BaseItem item) => item is Movie;

    /// <inheritdoc />
    public IEnumerable<ImageType> GetSupportedImages(BaseItem item) => [ImageType.Primary, ImageType.Backdrop, ImageType.Thumb];

    /// <inheritdoc />
    public async Task<IEnumerable<RemoteImageInfo>> GetImages(BaseItem item, CancellationToken cancellationToken)
    {
        if (!await HanaSearchAgain.IsSoloAsync(item, cancellationToken).ConfigureAwait(false))
        {
            return [];
        }

        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl))
        {
            return [];
        }

        using (var http = HanaSearchAgain.CreateSlowClient(clients, config))
        {
            try
            {
                var id = await HanaMetadataProvider.ResolveAsync(http, config.ScraperBaseUrl, item.ProviderIds, item.Path, item.Name, item.OriginalTitle, cancellationToken).ConfigureAwait(false);
                if (id is not null)
                {
                    logger.LogInformation("Hana: searching every source again for {Id}", id.CanonicalId);
                    if (!await ScraperClient.ScrapeAsync(http, config.ScraperBaseUrl, id.CanonicalId, cancellationToken).ConfigureAwait(false))
                    {
                        logger.LogWarning("Hana re-search failed for {Id}; showing stored images", id.CanonicalId);
                    }
                }
            }
            catch (Exception ex) when (ex is HttpRequestException || (ex is OperationCanceledException && !cancellationToken.IsCancellationRequested))
            {
                logger.LogWarning("Hana re-search failed for {Name}: {Message}", item.Name, ex.Message);
            }
        }

        return await new HanaImageProvider(clients, logger).CollectAsync(item, cancellationToken).ConfigureAwait(false);
    }

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        HanaImageProvider.FetchImageAsync(clients, url, cancellationToken);
}

/// <summary>Actress photos: re-run every photo source for the person.</summary>
public class HanaPersonImageSearchAgainProvider(IHttpClientFactory clients, ILogger<HanaPersonImageProvider> logger)
    : IRemoteImageProvider, IHasOrder
{
    /// <inheritdoc />
    public string Name => HanaSearchAgain.ProviderName;

    /// <inheritdoc />
    public int Order => 1;

    /// <inheritdoc />
    public bool Supports(BaseItem item) => item is Person;

    /// <inheritdoc />
    public IEnumerable<ImageType> GetSupportedImages(BaseItem item) => [ImageType.Primary];

    /// <inheritdoc />
    public async Task<IEnumerable<RemoteImageInfo>> GetImages(BaseItem item, CancellationToken cancellationToken)
    {
        if (!await HanaSearchAgain.IsSoloAsync(item, cancellationToken).ConfigureAwait(false))
        {
            return [];
        }

        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl))
        {
            return [];
        }

        using (var http = HanaSearchAgain.CreateSlowClient(clients, config))
        {
            try
            {
                var person = await HanaPeople.FindAsync(http, config.ScraperBaseUrl, item.ProviderIds, item.Name, cancellationToken).ConfigureAwait(false);
                if (person is not null)
                {
                    logger.LogInformation("Hana: searching every photo source again for {Name}", item.Name);
                    await ScraperClient.RefreshPersonAsync(http, config.ScraperBaseUrl, person.PersonId, cancellationToken).ConfigureAwait(false);
                }
            }
            catch (Exception ex) when (ex is HttpRequestException || (ex is OperationCanceledException && !cancellationToken.IsCancellationRequested))
            {
                logger.LogWarning("Hana photo re-search failed for {Name}: {Message}", item.Name, ex.Message);
            }
        }

        return await new HanaPersonImageProvider(clients, logger).CollectAsync(item, cancellationToken).ConfigureAwait(false);
    }

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        HanaImageProvider.FetchImageAsync(clients, url, cancellationToken);
}
