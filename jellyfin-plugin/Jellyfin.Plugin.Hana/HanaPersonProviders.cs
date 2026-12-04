using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Hana;

/// <summary>Shared lookup of a Jellyfin person in Hana's people records.</summary>
internal static class HanaPeople
{
    /// <summary>
    /// Find the Hana person for a Jellyfin person: by the Hana id stored on
    /// the person, else by name (any stage name or romanization).
    /// </summary>
    public static async Task<ScraperClient.PersonRecord?> FindAsync(
        HttpClient http, string baseUrl, IDictionary<string, string> providerIds, string? name, CancellationToken cancellationToken)
    {
        if (providerIds.TryGetValue(HanaMetadataProvider.ProviderKey, out var id) && !string.IsNullOrWhiteSpace(id))
        {
            var byId = await ScraperClient.GetPersonAsync(http, baseUrl, id, cancellationToken).ConfigureAwait(false);
            if (byId is not null)
            {
                return byId;
            }
        }

        return string.IsNullOrWhiteSpace(name)
            ? null
            : await ScraperClient.FindPersonAsync(http, baseUrl, name, cancellationToken).ConfigureAwait(false);
    }
}

/// <summary>
/// Actress photos from Hana (gfriends portraits, ThePornDB, JavBus avatars),
/// all offered in the person's "Edit images" dialog.
/// </summary>
public class HanaPersonImageProvider(IHttpClientFactory clients, ILogger<HanaPersonImageProvider> logger)
    : IRemoteImageProvider, IHasOrder
{
    /// <inheritdoc />
    public string Name => "Hana";

    /// <inheritdoc />
    public int Order => 0;

    /// <inheritdoc />
    public bool Supports(BaseItem item) => item is Person;

    /// <inheritdoc />
    public IEnumerable<ImageType> GetSupportedImages(BaseItem item) => [ImageType.Primary];

    /// <inheritdoc />
    public Task<IEnumerable<RemoteImageInfo>> GetImages(BaseItem item, CancellationToken cancellationToken)
    {
        HanaSearchAgain.MarkMain(item);
        return CollectAsync(item, cancellationToken);
    }

    /// <summary>Hana's stored photos for a person.</summary>
    internal async Task<IEnumerable<RemoteImageInfo>> CollectAsync(BaseItem item, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl))
        {
            return [];
        }

        using var http = HanaMetadataProvider.CreateClient(clients, config);
        ScraperClient.PersonRecord? person;
        try
        {
            person = await HanaPeople.FindAsync(http, config.ScraperBaseUrl, item.ProviderIds, item.Name, cancellationToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana person lookup timed out for {Name}", item.Name);
            return [];
        }

        if (person is null)
        {
            return [];
        }

        var count = person.Images.Count;
        return person.Images
            .Where(i => !string.IsNullOrWhiteSpace(i.ProxyUrl))
            .Select((i, index) => new RemoteImageInfo
            {
                ProviderName = "Hana (" + (i.Source ?? "photo") + ")",
                Type = ImageType.Primary,
                Url = i.ProxyUrl,
                Width = i.Width,
                Height = i.Height,
                Language = "en",
                // keep Hana's preferred order (best sources first)
                CommunityRating = 10.0 - (9.0 * index / Math.Max(1, count))
            })
            .ToArray();
    }

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        HanaImageProvider.FetchImageAsync(clients, url, cancellationToken);
}

/// <summary>
/// Adds Hana's person id and an "Also known as" line (every stage name) to
/// actresses, so former names are visible on her page.
/// </summary>
public class HanaPersonMetadataProvider(IHttpClientFactory clients, ILogger<HanaPersonMetadataProvider> logger)
    : IRemoteMetadataProvider<Person, PersonLookupInfo>, IHasOrder
{
    /// <inheritdoc />
    public string Name => "Hana";

    /// <inheritdoc />
    public int Order => 0;

    /// <inheritdoc />
    public async Task<MetadataResult<Person>> GetMetadata(PersonLookupInfo info, CancellationToken cancellationToken)
    {
        var result = new MetadataResult<Person>();
        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl))
        {
            return result;
        }

        using var http = HanaMetadataProvider.CreateClient(clients, config);
        ScraperClient.PersonRecord? person;
        try
        {
            person = await HanaPeople.FindAsync(http, config.ScraperBaseUrl, info.ProviderIds, info.Name, cancellationToken).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana person metadata timed out for {Name}", info.Name);
            return result;
        }

        if (person is null)
        {
            return result;
        }

        var item = new Person { OriginalTitle = person.NameJa };
        item.ProviderIds[HanaMetadataProvider.ProviderKey] = person.PersonId;
        var names = new List<string>();
        if (!string.IsNullOrWhiteSpace(person.NameJa))
        {
            names.Add(person.NameJa);
        }

        names.AddRange(person.AlsoKnownAs.Where(n => !string.IsNullOrWhiteSpace(n)));
        names = names.Where(n => !string.Equals(n, info.Name, StringComparison.OrdinalIgnoreCase))
            .Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        if (names.Count > 0)
        {
            item.Overview = "Also known as: " + string.Join(", ", names);
        }

        result.Item = item;
        result.HasMetadata = true;
        return result;
    }

    /// <inheritdoc />
    public async Task<IEnumerable<RemoteSearchResult>> GetSearchResults(PersonLookupInfo searchInfo, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl) || string.IsNullOrWhiteSpace(searchInfo.Name))
        {
            return [];
        }

        using var http = HanaMetadataProvider.CreateClient(clients, config);
        var hits = await ScraperClient.SearchPeopleAsync(http, config.ScraperBaseUrl, searchInfo.Name, cancellationToken).ConfigureAwait(false);
        return hits.Select(p =>
        {
            var r = new RemoteSearchResult
            {
                Name = p.NameEn ?? p.NameJa ?? p.PersonId,
                SearchProviderName = Name,
                ImageUrl = p.Images.FirstOrDefault()?.ProxyUrl,
                Overview = p.AlsoKnownAs.Count > 0 ? "Also known as: " + string.Join(", ", p.AlsoKnownAs) : null
            };
            r.ProviderIds[HanaMetadataProvider.ProviderKey] = p.PersonId;
            return r;
        }).ToArray();
    }

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        HanaImageProvider.FetchImageAsync(clients, url, cancellationToken);
}
