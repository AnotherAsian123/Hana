using System.Net;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Hana;

/// <summary>Supplies poster (Primary), fanart (Backdrop) and thumb images from Hana.</summary>
public class HanaImageProvider(IHttpClientFactory clients, ILogger<HanaImageProvider> logger)
    : IRemoteImageProvider, IHasOrder
{
    /// <inheritdoc />
    public string Name => "Hana";

    /// <inheritdoc />
    public int Order => 0;

    /// <inheritdoc />
    public bool Supports(BaseItem item) => item is Movie;

    /// <inheritdoc />
    public IEnumerable<ImageType> GetSupportedImages(BaseItem item) => [ImageType.Primary, ImageType.Backdrop, ImageType.Thumb];

    /// <inheritdoc />
    public Task<IEnumerable<RemoteImageInfo>> GetImages(BaseItem item, CancellationToken cancellationToken)
    {
        HanaSearchAgain.MarkMain(item);
        return CollectAsync(item, cancellationToken);
    }

    /// <summary>Hana's stored poster / fanart options for a movie.</summary>
    internal async Task<IEnumerable<RemoteImageInfo>> CollectAsync(BaseItem item, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl))
        {
            return [];
        }

        using var http = HanaMetadataProvider.CreateClient(clients, config);
        ScraperClient.Release? release;
        try
        {
            var id = await HanaMetadataProvider.ResolveAsync(http, config.ScraperBaseUrl, item.ProviderIds, item.Path, item.Name, item.OriginalTitle, cancellationToken).ConfigureAwait(false);
            if (id is null)
            {
                return [];
            }

            release = await ScraperClient.GetReleaseAsync(http, config.ScraperBaseUrl, id.CanonicalId, config.ScrapeOnDemand, cancellationToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana image lookup timed out for {Name}", item.Name);
            return [];
        }

        var images = new List<RemoteImageInfo>();
        if (release is null)
        {
            return images;
        }

        // current defaults first (what an automatic refresh picks) ...
        foreach (var image in release.Images)
        {
            var url = GetImageUrl(config.ScraperBaseUrl, image);
            if (url is null || string.IsNullOrWhiteSpace(image.Kind))
            {
                continue;
            }

            var kind = image.Kind.ToLowerInvariant();
            if (kind == "poster")
            {
                images.Add(Info(url, ImageType.Primary, image));
            }
            else if (kind is "fanart" or "banner" or "backdrop")
            {
                images.Add(Info(url, ImageType.Backdrop, image));
                images.Add(Info(url, ImageType.Thumb, image));
            }
        }

        // ... then every alternative Hana found (Plex-style choice in "Edit images")
        List<ScraperClient.Candidate> candidates;
        try
        {
            candidates = await ScraperClient.GetCandidatesAsync(http, config.ScraperBaseUrl, release.Id, cancellationToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            candidates = [];
        }

        foreach (var c in candidates.Where(c => !string.IsNullOrWhiteSpace(c.Url)))
        {
            var label = (c.Provider ?? "Hana") + (c.Cropped ? " (front cover)" : string.Empty);
            switch (c.Kind)
            {
                case "poster":
                    images.Add(Candidate(c, ImageType.Primary, label, 8));
                    break;
                case "fanart":
                    images.Add(Candidate(c, ImageType.Backdrop, label, 8));
                    images.Add(Candidate(c, ImageType.Thumb, label, 8));
                    break;
                case "sample":
                    images.Add(Candidate(c, ImageType.Backdrop, label + " (scene)", 5));
                    break;
            }
        }

        return images;
    }

    // Jellyfin orders choices by language, then CommunityRating: the current
    // default (10) first, jacket options (8), then scene shots (5).
    private static RemoteImageInfo Candidate(ScraperClient.Candidate c, ImageType type, string provider, double rating) => new()
    {
        ProviderName = provider,
        Type = type,
        Url = c.Url,
        Width = c.Width,
        Height = c.Height,
        Language = "en",
        CommunityRating = rating
    };

    private RemoteImageInfo Info(string url, ImageType type, ScraperClient.Image image) => new()
    {
        ProviderName = Name,
        Type = type,
        Url = url,
        Width = image.Width,
        Height = image.Height,
        Language = "en",
        CommunityRating = 10
    };

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        FetchImageAsync(clients, url, cancellationToken);

    internal static string? PickUrl(string baseUrl, IEnumerable<ScraperClient.Image>? images, string kind) =>
        images?.Where(i => string.Equals(i.Kind, kind, StringComparison.OrdinalIgnoreCase))
            .Select(i => GetImageUrl(baseUrl, i)).OfType<string>().FirstOrDefault();

    /// <summary>
    /// Build the image URL from the configured base URL + the file name, so it
    /// always points at the Hana address Jellyfin can reach (whatever the
    /// server thinks its own address is).
    /// </summary>
    internal static string? GetImageUrl(string baseUrl, ScraperClient.Image image)
    {
        var directory = GetImageDirectory(baseUrl);
        if (directory is null)
        {
            return null;
        }

        var source = image.Path;
        if (string.IsNullOrWhiteSpace(source) && Uri.TryCreate(image.Url, UriKind.Absolute, out var absolute))
        {
            source = absolute.AbsolutePath;
        }

        var fileName = Path.GetFileName(source?.Replace('\\', '/'));
        if (string.IsNullOrWhiteSpace(fileName) || fileName is "." or "..")
        {
            return null;
        }

        return new Uri(directory, Uri.EscapeDataString(fileName)).AbsoluteUri;
    }

    internal static Task<HttpResponseMessage> FetchImageAsync(IHttpClientFactory clients, string url, CancellationToken cancellationToken) =>
        FetchImageCoreAsync(clients, url, cancellationToken);

    private static async Task<HttpResponseMessage> FetchImageCoreAsync(IHttpClientFactory clients, string url, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        var directory = GetImageDirectory(config?.ScraperBaseUrl);
        if (directory is null || config is null
            || !Uri.TryCreate(url, UriKind.Absolute, out var image)
            || image.GetLeftPart(UriPartial.Authority) != directory.GetLeftPart(UriPartial.Authority)
            || !IsHanaImagePath(image.AbsolutePath, directory.AbsolutePath))
        {
            return new HttpResponseMessage(HttpStatusCode.NotFound);
        }

        var http = HanaMetadataProvider.CreateClient(clients, config);
        return await http.GetAsync(image, cancellationToken).ConfigureAwait(false);
    }

    // only ever fetch Hana's own image routes (posters, candidates, people photos)
    private static bool IsHanaImagePath(string path, string imagesDir) =>
        path.StartsWith(imagesDir, StringComparison.Ordinal)
        || path.StartsWith("/v1/candidates/", StringComparison.Ordinal)
        || (path.StartsWith("/v1/people/", StringComparison.Ordinal) && path.Contains("/images/", StringComparison.Ordinal));

    private static Uri? GetImageDirectory(string? baseUrl)
    {
        if (string.IsNullOrWhiteSpace(baseUrl)
            || !Uri.TryCreate(baseUrl.TrimEnd('/') + "/", UriKind.Absolute, out var root)
            || root.Scheme is not ("http" or "https"))
        {
            return null;
        }

        return new Uri(root, "images/");
    }
}
